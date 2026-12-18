"""A varredura que descobre quais imoveis nao mostram foto. TEC-405, D2.

Molde da `indexar_catalogo`: a pendencia e DERIVADA do estado da linha, e nao
avisada por quem escreve. Imovel e pendente quando a lista de fotos mudou
desde a ultima verificacao (`fotos_verificadas IS DISTINCT FROM fotos`) ou
quando a ultima tentativa passou de 24 horas -- link externo morre com o tempo,
e so reverificar o descobre. Quem escreve `fotos` (upload, edicao, CSV, corrida
do `ON CONFLICT`) nao precisa saber que esta varredura existe.

A ordem da fila e "nunca tentado primeiro, depois quem foi tentado ha mais
tempo". `fotos_verificadas_em` e a ultima TENTATIVA, bem-sucedida ou nao: o
imovel cuja verificacao levanta sempre (ex.: 403 do armazem) grava so a
tentativa e vai para o fim, em vez de voltar ao topo em toda passagem e, com
`limite` deles, impedir que qualquer outro seja verificado.

**Esta varredura nunca toca `updated_at`.** Ele e o pre-filtro de reindexacao
da `indexar_catalogo`: carimba-lo aqui reembedaria o catalogo inteiro a cada
verificacao.
"""

import asyncio
import uuid
from typing import Any

import httpx
import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from mobia.app.config import Settings, get_settings
from mobia.domain.catalogo.verificacao_de_fotos import Resolvedor, alguma_abre, resolver_dns
from mobia.domain.midia.armazem import ArmazemDeMidia
from mobia.infra.db import engine_de

log = structlog.get_logger(__name__)

# Chave do lock consultivo, derivada do nome do job (o espaco de
# `pg_advisory_lock` e global no banco; ver `indexar_catalogo.py`):
#
#     python -c "import hashlib; print(int.from_bytes(
#         hashlib.sha256(b'mobia.verificar_fotos').digest()[:8],
#         'big', signed=True))"
_CHAVE_DO_LOCK = -4127876486944434336

# Lock de SESSAO numa `AsyncConnection` segurada pela passagem inteira, pelas
# razoes medidas em `indexar_catalogo.py`: o lock precisa sobreviver ao
# `rollback()` e a conexao nao pode voltar ao pool com ele tomado.
_TOMAR_O_LOCK = text("SELECT pg_try_advisory_lock(:chave)")
_SOLTAR_O_LOCK = text("SELECT pg_advisory_unlock(:chave)")

# Sem `FOR UPDATE`: a passagem fica minutos em I/O de rede, e segurar lock de
# linha esse tempo todo bloquearia o admin editando o imovel. A exclusao entre
# passagens e o lock consultivo; a corrida com o admin e o compare-and-set da
# gravacao. Sem prioridade para lista alterada: ela forcaria o imovel de erro
# permanente (que nunca grava `fotos_verificadas`) a ficar sempre no topo.
_SELECIONAR_PENDENTES = text(
    """
    SELECT id, fotos FROM imoveis
     WHERE cardinality(fotos) > 0
       AND (fotos_verificadas IS DISTINCT FROM fotos
            OR fotos_verificadas_em < now() - interval '24 hours')
     ORDER BY fotos_verificadas_em NULLS FIRST, id
     LIMIT :limite
    """
)

# `fotos = :lidas` e o compare-and-set: o veredito vale para a lista que foi
# LIDA, e se ela mudou durante a verificacao nada e gravado -- gravar marcaria a
# lista nova com o resultado da velha. `clock_timestamp()` pelo mesmo relogio do
# banco que o resto do repo usa.
_GRAVAR = text(
    """
    UPDATE imoveis
       SET fotos_verificadas = CAST(:lidas AS text[]),
           fotos_abrem = :abrem,
           fotos_verificadas_em = clock_timestamp()
     WHERE id = :id AND fotos = CAST(:lidas AS text[])
    """
)

# So a tentativa, com o mesmo compare-and-set: nao toca `fotos_verificadas` nem
# `fotos_abrem`, entao o imovel segue pendente mas passa para o fim da fila.
_GRAVAR_TENTATIVA = text(
    """
    UPDATE imoveis
       SET fotos_verificadas_em = clock_timestamp()
     WHERE id = :id AND fotos = CAST(:lidas AS text[])
    """
)


async def verificar_fotos(ctx: dict[str, Any], limite: int | None = None) -> int:
    """Uma passagem. Devolve quantos imoveis foram GRAVADOS.

    Chaves opcionais de `ctx`, para teste: `cliente_http_fotos` e
    `resolvedor_dns`.
    """
    session_factory = ctx["session_factory"]
    settings: Settings = ctx.get("settings") or get_settings()

    async with engine_de(session_factory).connect() as conexao:
        concedido = await conexao.scalar(_TOMAR_O_LOCK, {"chave": _CHAVE_DO_LOCK})
        await conexao.rollback()

        if not concedido:
            log.info("verificacao_de_fotos_ja_em_curso")
            return 0

        try:
            return await _uma_passagem(ctx, session_factory, settings, limite)
        finally:
            await _soltar_o_lock(conexao)


async def _soltar_o_lock(conexao: AsyncConnection) -> None:
    """Solta o lock sem nunca devolver ao pool a conexao que ainda o segura.

    `BaseException` porque o cancelamento do `job_timeout` pode cair aqui. Nao
    repropaga: roda num `finally` e substituiria a excecao da passagem.
    `invalidate()` fecha a conexao fisica, o que solta o lock de qualquer jeito.
    """
    try:
        await conexao.execute(_SOLTAR_O_LOCK, {"chave": _CHAVE_DO_LOCK})
        await conexao.rollback()
    except BaseException as erro:
        try:
            await conexao.invalidate()
        except BaseException:
            pass
        log.warning(
            "verificacao_de_fotos_lock_nao_solto",
            chave=_CHAVE_DO_LOCK,
            tipo=type(erro).__name__,
        )


async def _registrar_tentativa(
    session_factory: Any, identificador: uuid.UUID, lidas: list[str]
) -> None:
    """Carimba so a tentativa. Se isto tambem falhar, so loga: o imovel volta na
    passagem seguinte, que e o custo aceito de nao poder gravar nada."""
    try:
        async with session_factory() as escrita:
            await escrita.execute(_GRAVAR_TENTATIVA, {"id": identificador, "lidas": lidas})
            await escrita.commit()
    except Exception as erro:
        log.warning(
            "verificacao_de_fotos_tentativa_nao_gravada",
            imovel_id=str(identificador),
            tipo=type(erro).__name__,
        )


async def _uma_passagem(
    ctx: dict[str, Any],
    session_factory: Any,
    settings: Settings,
    limite: int | None,
) -> int:
    teto = limite if limite is not None else settings.fotos_verificacao_limite_por_passagem

    async with session_factory() as session:
        candidatos = [
            (linha.id, list(linha.fotos))
            for linha in await session.execute(_SELECIONAR_PENDENTES, {"limite": teto})
        ]
        # Solta a transacao antes de qualquer I/O de rede.
        await session.rollback()

    if not candidatos:
        return 0

    armazem: ArmazemDeMidia = ctx["armazem"]
    resolvedor: Resolvedor = ctx.get("resolvedor_dns") or resolver_dns
    cliente_do_teste: httpx.AsyncClient | None = ctx.get("cliente_http_fotos")
    # `trust_env=False`: o httpx le HTTP_PROXY/HTTPS_PROXY do ambiente, e um
    # proxy intermediaria a conexao -- a checagem anti-SSRF resolve e julga o
    # IP do host, mas quem conectaria seria o proxy, que alcanca o que o
    # servidor nao deveria.
    cliente = cliente_do_teste or httpx.AsyncClient(trust_env=False)

    semaforo = asyncio.Semaphore(settings.fotos_verificacao_paralelismo)
    # Contado de dentro das tarefas, e nao do retorno do `gather`: quando o
    # prazo estoura o grupo e cancelado e nao devolve nada, mas o que ja foi
    # gravado continua valendo.
    gravados = 0

    async def um(identificador: uuid.UUID, lidas: list[str]) -> None:
        nonlocal gravados
        # Nenhuma excecao sai daqui: uma que escapasse derrubaria o TaskGroup, e
        # com ele as tarefas irmas.
        try:
            async with semaforo:
                # Erro do armazem (foto nossa): gravar "quebrada" por falha de
                # infraestrutura esconderia da vitrine um imovel que esta bom.
                abrem = await alguma_abre(
                    lidas, armazem=armazem, cliente=cliente, resolver=resolvedor
                )
        except Exception as erro:
            log.warning(
                "verificacao_de_fotos_falhou",
                imovel_id=str(identificador),
                tipo=type(erro).__name__,
            )
            await _registrar_tentativa(session_factory, identificador, lidas)
            return
        try:
            # Falha de conexao na gravacao (WinError 64) entra aqui tambem.
            async with session_factory() as escrita:
                resultado = await escrita.execute(
                    _GRAVAR, {"id": identificador, "lidas": lidas, "abrem": abrem}
                )
                await escrita.commit()
        except Exception as erro:
            log.warning(
                "verificacao_de_fotos_falhou",
                imovel_id=str(identificador),
                tipo=type(erro).__name__,
            )
            return
        if resultado.rowcount == 1:
            gravados += 1

    prazo_estourado = False
    try:
        # TaskGroup, e nao `gather`: ao estourar o prazo (ou sair por qualquer
        # motivo) ele cancela e AGUARDA as tarefas, entao nenhuma sobrevive ao
        # `finally`, que fecha o cliente e solta o lock consultivo.
        async with asyncio.timeout(settings.fotos_verificacao_prazo_s):
            async with asyncio.TaskGroup() as grupo:
                for identificador, lidas in candidatos:
                    grupo.create_task(um(identificador, lidas))
    except TimeoutError:
        prazo_estourado = True
    finally:
        if cliente_do_teste is None:
            await cliente.aclose()

    log.info(
        "verificacao_de_fotos_passagem",
        candidatos=len(candidatos),
        gravados=gravados,
        prazo_estourado=prazo_estourado,
    )
    return gravados
