"""Decide se alguma foto de um imovel abre. TEC-405, D3.

A pergunta e "alguma abre?", entao a lista e percorrida em ordem e para na
primeira que responde sim: na lista tipica a primeira basta.

**Risco aceito: DNS rebinding.** Entre a checagem do IP e a conexao o nome
pode passar a resolver para outro endereco. Fechar isso exigiria fixar o IP
na conexao com transporte proprio. Aceito porque so o ADMIN escreve `fotos`
(`GERIR_CATALOGO`) e a resposta nao e devolvida a ninguem -- o servidor so
olha status, `Content-Type` e 16 bytes.

**SSRF e obrigatoria aqui**: a URL e escrita pelo admin ou pelo CSV e o
servidor a acessa. Por isso cada requisicao, e cada salto de redirecionamento
(seguido a mao, `follow_redirects=False`), resolve o host e exige que TODO
endereco seja publico.
"""

import asyncio
import ipaddress
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager

import httpx

from mobia.domain.catalogo.fotos import chave_do_armazem, detectar_formato
from mobia.domain.midia.armazem import ArmazemDeMidia

Resolvedor = Callable[[str, int], Awaitable[list[str]]]

TIMEOUT_POR_FOTO_S = 5.0
MAX_REDIRECIONAMENTOS = 3
PORTAS_PERMITIDAS = frozenset({80, 443})
BYTES_LIDOS_NO_GET = 16

_FOTO_NOSSA = re.compile(
    r"^/api/v1/imoveis/(?P<imovel>[0-9a-f-]{36})/fotos/(?P<foto>[0-9a-f-]{36})$"
)
_EXTENSOES = ("jpg", "png", "webp")
_STATUS_DE_REDIRECIONAMENTO = frozenset({301, 302, 303, 307, 308})
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
# Sem compressao: o httpx anuncia `gzip, deflate` por padrao e `aiter_bytes`
# descomprime um chunk inteiro antes do `break` de 16 bytes (bomba de
# descompressao); com `identity` o servidor manda o corpo cru.
_HEADERS_BASE = {"Accept-Encoding": "identity"}


async def resolver_dns(host: str, porta: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, porta, type=0)
    return [str(info[4][0]) for info in infos]


def _publico(ip: str) -> bool:
    # Texto que nao e IP sobe como ValueError e vira "quebrada" no chamador. Escopo
    # (`fe80::1%eth0`) e aceito desde o Python 3.9 e cai em `is_global` False.
    endereco = ipaddress.ip_address(ip)
    if isinstance(endereco, ipaddress.IPv6Address):
        # ::ffff:10.0.0.1 e o 10.0.0.1 por outro nome: julga-se o IPv4 embutido.
        if endereco.ipv4_mapped is not None:
            endereco = endereco.ipv4_mapped
        # 64:ff9b::/96 (NAT64) e `is_global` True, mas numa rede com tradutor o
        # pacote chega ao IPv4 dos ultimos 32 bits (ex.: 169.254.169.254).
        elif endereco in _NAT64:
            endereco = ipaddress.IPv4Address(int(endereco) & 0xFFFFFFFF)
    return endereco.is_global


async def _destino_permitido(url: httpx.URL, resolver: Resolvedor) -> bool:
    if url.scheme not in {"http", "https"} or not url.host:
        return False
    porta = url.port or (443 if url.scheme == "https" else 80)
    if porta not in PORTAS_PERMITIDAS:
        return False
    try:
        enderecos = [str(ipaddress.ip_address(url.host))]  # IP literal: sem DNS
    except ValueError:
        # raw_host (IDNA 2008) e o nome em que o httpx de fato conecta; o
        # `host` Unicode pode codificar diferente (`faß.de`) e a checagem
        # aprovaria um host e a conexao iria para outro.
        enderecos = await resolver(url.raw_host.decode("ascii"), porta)
    # Lista vazia nao e "todos publicos": sem endereco nao ha o que conectar.
    return bool(enderecos) and all(_publico(ip) for ip in enderecos)


@asynccontextmanager
async def _abrir(
    cliente: httpx.AsyncClient,
    metodo: str,
    url: httpx.URL,
    resolver: Resolvedor,
    headers: dict[str, str] | None = None,
) -> AsyncIterator[httpx.Response | None]:
    """Resposta final depois dos redirecionamentos, ou `None` se algum salto
    for proibido ou passar do teto. O corpo so e lido por quem chamar."""
    atual = url
    for salto in range(MAX_REDIRECIONAMENTOS + 1):
        if not await _destino_permitido(atual, resolver):
            yield None
            return
        async with cliente.stream(
            metodo, atual, headers={**_HEADERS_BASE, **(headers or {})}, follow_redirects=False
        ) as resposta:
            destino = resposta.headers.get("Location")
            if resposta.status_code not in _STATUS_DE_REDIRECIONAMENTO or not destino:
                yield resposta
                return
            if salto == MAX_REDIRECIONAMENTOS:
                yield None
                return
            atual = atual.join(destino)
    yield None  # inalcancavel: o laco sempre retorna dentro


def _e_imagem(resposta: httpx.Response) -> bool:
    return resposta.headers.get("Content-Type", "").lower().startswith("image/")


async def _externa_abre(cliente: httpx.AsyncClient, url: str, resolver: Resolvedor) -> bool:
    destino = httpx.URL(url)  # InvalidURL e tratada no chamador
    async with _abrir(cliente, "HEAD", destino, resolver) as resposta:
        if resposta is None:
            return False
        if resposta.is_success and _e_imagem(resposta):
            return True
    # Varios hosts recusam HEAD, e CDNs servem imagem como octet-stream: nao
    # marcar como quebrada o que abre num navegador.
    headers = {"Range": f"bytes=0-{BYTES_LIDOS_NO_GET - 1}"}
    async with _abrir(cliente, "GET", destino, resolver, headers) as resposta:
        if resposta is None or not resposta.is_success:
            return False
        if _e_imagem(resposta):
            return True
        lidos = b""
        # Servidor que ignora Range manda o corpo inteiro: sai do bloco com 16
        # bytes, o que fecha a conexao em vez de baixar tudo.
        async for pedaco in resposta.aiter_bytes():
            lidos += pedaco
            if len(lidos) >= BYTES_LIDOS_NO_GET:
                break
        return detectar_formato(lidos) is not None


async def _foto_abre(
    foto: str, *, armazem: ArmazemDeMidia, cliente: httpx.AsyncClient, resolver: Resolvedor
) -> bool:
    # O id do imovel vem da URL, nao do imovel em verificacao: uma URL colada
    # de outro imovel aponta para o arquivo do outro.
    nossa = _FOTO_NOSSA.match(foto)
    if nossa:
        for extensao in _EXTENSOES:
            chave = chave_do_armazem(nossa["imovel"], nossa["foto"], extensao)
            if await armazem.existe(chave):
                return True
        return False
    if not foto.startswith(("http://", "https://")):
        return False
    try:
        async with asyncio.timeout(TIMEOUT_POR_FOTO_S):
            return await _externa_abre(cliente, foto, resolver)
    # Timeout, conexao recusada, DNS (OSError), TLS e URL malformada contam
    # como quebrada: o que o servidor nao abre em 5 s tambem nao abre para o lead.
    except (httpx.HTTPError, httpx.InvalidURL, OSError, TimeoutError, ValueError):
        return False


async def alguma_abre(
    fotos: Sequence[str],
    *,
    armazem: ArmazemDeMidia,
    cliente: httpx.AsyncClient,
    resolver: Resolvedor = resolver_dns,
) -> bool:
    for foto in fotos:
        if await _foto_abre(foto, armazem=armazem, cliente=cliente, resolver=resolver):
            return True
    return False
