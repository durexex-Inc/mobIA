"""TEC-405, D3: decidir se alguma foto de um imovel abre.

Toda rede passa pelo `httpx.MockTransport` e por um resolvedor falso: nenhum
teste aqui abre socket. "Nunca conectou" se prova com o contador do handler.
"""

import socket
from collections.abc import Callable
from pathlib import Path

import httpx

from mobia.domain.catalogo import fotos as fotos_dominio
from mobia.domain.catalogo.verificacao_de_fotos import alguma_abre
from mobia.domain.midia.armazem import ArmazemLocal

IMOVEL_A = "11111111-1111-1111-1111-111111111111"
IMOVEL_B = "22222222-2222-2222-2222-222222222222"
FOTO = "33333333-3333-3333-3333-333333333333"
JPEG = b"\xff\xd8\xff" + b"\x00" * 13

_DNS = {
    "img.exemplo.com": ["93.184.216.34"],
    "interno.exemplo.com": ["10.0.0.5"],
    "misto.exemplo.com": ["93.184.216.34", "192.168.0.1"],
}


async def _resolvedor(host: str, porta: int) -> list[str]:
    return _DNS[host]


async def _dns_quebrado(host: str, porta: int) -> list[str]:
    raise socket.gaierror("nome nao resolve")


class _Rede:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requisicoes: list[httpx.Request] = []
        self._handler = handler

    def __call__(self, requisicao: httpx.Request) -> httpx.Response:
        self.requisicoes.append(requisicao)
        return self._handler(requisicao)

    @property
    def metodos(self) -> list[str]:
        return [r.method for r in self.requisicoes]


async def _abre(
    fotos: list[str],
    handler: Callable[[httpx.Request], httpx.Response],
    tmp_path: Path,
    *,
    resolver=_resolvedor,
) -> tuple[bool, _Rede]:
    rede = _Rede(handler)
    async with httpx.AsyncClient(transport=httpx.MockTransport(rede)) as cliente:
        resultado = await alguma_abre(
            fotos, armazem=ArmazemLocal(tmp_path), cliente=cliente, resolver=resolver
        )
    return resultado, rede


def _imagem(tipo: str = "image/jpeg") -> Callable[[httpx.Request], httpx.Response]:
    return lambda _r: httpx.Response(200, headers={"Content-Type": tipo})


def _falha(_r: httpx.Request) -> httpx.Response:
    raise AssertionError("nao devia conectar")


async def test_lista_vazia_nao_abre(tmp_path: Path) -> None:
    resultado, _ = await _abre([], _falha, tmp_path)
    assert resultado is False


async def test_foto_nossa_que_existe_abre(tmp_path: Path) -> None:
    armazem = ArmazemLocal(tmp_path)
    await armazem.guardar(fotos_dominio.chave_do_armazem(IMOVEL_A, FOTO, "png"), b"x")
    url = f"/api/v1/imoveis/{IMOVEL_A}/fotos/{FOTO}"
    resultado, rede = await _abre([url], _falha, tmp_path)
    assert resultado is True
    assert rede.requisicoes == []


async def test_foto_nossa_usa_o_id_da_url_e_nao_outro(tmp_path: Path) -> None:
    armazem = ArmazemLocal(tmp_path)
    await armazem.guardar(fotos_dominio.chave_do_armazem(IMOVEL_B, FOTO, "jpg"), b"x")
    url = f"/api/v1/imoveis/{IMOVEL_A}/fotos/{FOTO}"
    resultado, _ = await _abre([url], _falha, tmp_path)
    assert resultado is False


async def test_foto_nossa_sem_arquivo_nao_abre(tmp_path: Path) -> None:
    url = f"/api/v1/imoveis/{IMOVEL_A}/fotos/{FOTO}"
    resultado, _ = await _abre([url], _falha, tmp_path)
    assert resultado is False


async def test_externa_head_com_image_abre(tmp_path: Path) -> None:
    resultado, rede = await _abre(["https://img.exemplo.com/a.jpg"], _imagem(), tmp_path)
    assert resultado is True
    assert rede.metodos == ["HEAD"]


async def test_externa_head_403_cai_no_get_com_range(tmp_path: Path) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.method == "HEAD":
            return httpx.Response(403)
        return httpx.Response(206, headers={"Content-Type": "image/png"}, content=b"\x89PNG")

    resultado, rede = await _abre(["https://img.exemplo.com/a.png"], handler, tmp_path)
    assert resultado is True
    assert rede.metodos == ["HEAD", "GET"]
    assert rede.requisicoes[1].headers["Range"] == "bytes=0-15"


async def test_externa_octet_stream_com_bytes_de_jpeg_abre(tmp_path: Path) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        corpo = JPEG if r.method == "GET" else b""
        return httpx.Response(
            200, headers={"Content-Type": "application/octet-stream"}, content=corpo
        )

    resultado, _ = await _abre(["https://img.exemplo.com/a"], handler, tmp_path)
    assert resultado is True


async def test_externa_octet_stream_com_html_nao_abre(tmp_path: Path) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        corpo = b"<html><body>oi</body></html>" if r.method == "GET" else b""
        return httpx.Response(
            200, headers={"Content-Type": "application/octet-stream"}, content=corpo
        )

    resultado, _ = await _abre(["https://img.exemplo.com/a"], handler, tmp_path)
    assert resultado is False


async def test_externa_404_nos_dois_nao_abre(tmp_path: Path) -> None:
    resultado, rede = await _abre(
        ["https://img.exemplo.com/a.jpg"], lambda _r: httpx.Response(404), tmp_path
    )
    assert resultado is False
    assert rede.metodos == ["HEAD", "GET"]


async def test_servidor_que_ignora_range_le_so_16_bytes(tmp_path: Path) -> None:
    lidos = 0

    async def corpo():
        nonlocal lidos
        yield JPEG
        for _ in range(500):
            lidos += 1
            yield b"x" * 10_000

    def handler(r: httpx.Request) -> httpx.Response:
        if r.method == "HEAD":
            return httpx.Response(405)
        return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=corpo())

    resultado, _ = await _abre(["https://img.exemplo.com/a.jpg"], handler, tmp_path)
    assert resultado is True
    # Os primeiros 16 bytes ja bastam: o stream nao pode ser drenado.
    assert lidos < 500


async def test_host_privado_nao_conecta(tmp_path: Path) -> None:
    resultado, rede = await _abre(["http://interno.exemplo.com/a.jpg"], _falha, tmp_path)
    assert resultado is False
    assert rede.requisicoes == []


async def test_host_com_um_ip_privado_entre_varios_nao_conecta(tmp_path: Path) -> None:
    resultado, rede = await _abre(["http://misto.exemplo.com/a.jpg"], _falha, tmp_path)
    assert resultado is False
    assert rede.requisicoes == []


async def test_ip_literal_de_metadados_nao_conecta(tmp_path: Path) -> None:
    resultado, rede = await _abre(["http://169.254.169.254/x"], _falha, tmp_path)
    assert resultado is False
    assert rede.requisicoes == []


async def test_nat64_com_ipv4_de_metadados_nao_conecta(tmp_path: Path) -> None:
    # 64:ff9b::a9fe:a9fe e `is_global` True, mas num tradutor NAT64 chega a
    # 169.254.169.254: julga-se o IPv4 embutido.
    resultado, rede = await _abre(["http://[64:ff9b::a9fe:a9fe]/x"], _falha, tmp_path)
    assert resultado is False
    assert rede.requisicoes == []


async def test_get_e_head_pedem_identity_para_nao_descomprimir(tmp_path: Path) -> None:
    resultado, rede = await _abre(
        ["https://img.exemplo.com/a"],
        lambda r: (
            httpx.Response(405)
            if r.method == "HEAD"
            else httpx.Response(
                200, content=JPEG, headers={"Content-Type": "application/octet-stream"}
            )
        ),
        tmp_path,
    )
    assert resultado is True
    assert rede.metodos == ["HEAD", "GET"]
    assert [r.headers["accept-encoding"] for r in rede.requisicoes] == ["identity", "identity"]


async def test_redirecionamento_para_interno_nao_segue(tmp_path: Path) -> None:
    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://interno.exemplo.com/a.jpg"})

    resultado, rede = await _abre(["https://img.exemplo.com/a.jpg"], handler, tmp_path)
    assert resultado is False
    assert len(rede.requisicoes) == 1


async def test_redirecionamento_valido_e_seguido(tmp_path: Path) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/a.jpg":
            return httpx.Response(301, headers={"Location": "https://img.exemplo.com/b.jpg"})
        return httpx.Response(200, headers={"Content-Type": "image/jpeg"})

    resultado, rede = await _abre(["http://img.exemplo.com/a.jpg"], handler, tmp_path)
    assert resultado is True
    assert [r.url.path for r in rede.requisicoes] == ["/a.jpg", "/b.jpg"]


async def test_mais_de_tres_redirecionamentos_nao_abre(tmp_path: Path) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        n = int(r.url.path.strip("/") or 0)
        return httpx.Response(302, headers={"Location": f"/{n + 1}"})

    resultado, _ = await _abre(["https://img.exemplo.com/0"], handler, tmp_path)
    assert resultado is False


async def test_tres_redirecionamentos_ainda_abre(tmp_path: Path) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        n = int(r.url.path.strip("/") or 0)
        if n < 3:
            return httpx.Response(302, headers={"Location": f"/{n + 1}"})
        return httpx.Response(200, headers={"Content-Type": "image/jpeg"})

    resultado, _ = await _abre(["https://img.exemplo.com/0"], handler, tmp_path)
    assert resultado is True


async def test_porta_fora_de_80_443_nao_conecta(tmp_path: Path) -> None:
    resultado, rede = await _abre(["http://img.exemplo.com:6380/a"], _falha, tmp_path)
    assert resultado is False
    assert rede.requisicoes == []


async def test_esquema_que_nao_e_http_nao_abre(tmp_path: Path) -> None:
    resultado, rede = await _abre(["ftp://img.exemplo.com/a.jpg", "foto.jpg"], _falha, tmp_path)
    assert resultado is False
    assert rede.requisicoes == []


async def test_timeout_conta_como_quebrada(tmp_path: Path) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("lento", request=r)

    resultado, _ = await _abre(["https://img.exemplo.com/a.jpg"], handler, tmp_path)
    assert resultado is False


async def test_dns_que_falha_conta_como_quebrada(tmp_path: Path) -> None:
    resultado, rede = await _abre(
        ["https://img.exemplo.com/a.jpg"], _falha, tmp_path, resolver=_dns_quebrado
    )
    assert resultado is False
    assert rede.requisicoes == []


async def test_primeira_quebrada_segunda_boa_abre(tmp_path: Path) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/ruim.jpg":
            return httpx.Response(404)
        return httpx.Response(200, headers={"Content-Type": "image/jpeg"})

    resultado, _ = await _abre(
        ["https://img.exemplo.com/ruim.jpg", "https://img.exemplo.com/boa.jpg"], handler, tmp_path
    )
    assert resultado is True


async def test_para_na_primeira_que_abre(tmp_path: Path) -> None:
    resultado, rede = await _abre(
        ["https://img.exemplo.com/boa.jpg", "https://img.exemplo.com/outra.jpg"],
        _imagem(),
        tmp_path,
    )
    assert resultado is True
    assert [r.url.path for r in rede.requisicoes] == ["/boa.jpg"]


async def test_url_malformada_conta_como_quebrada(tmp_path: Path) -> None:
    resultado, rede = await _abre(["http://img.exemplo.com:abc/a"], _falha, tmp_path)
    assert resultado is False
    assert rede.requisicoes == []


async def test_resolvedor_recebe_o_host_em_que_o_httpx_conecta(tmp_path: Path) -> None:
    recebidos: list[str] = []

    async def resolver(host: str, porta: int) -> list[str]:
        recebidos.append(host)
        return ["10.0.0.5"]

    resultado, _ = await _abre(["http://faß.de/a"], _falha, tmp_path, resolver=resolver)
    assert resultado is False
    assert recebidos == ["xn--fa-hia.de"]
