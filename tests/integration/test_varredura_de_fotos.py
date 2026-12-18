"""A varredura que verifica as fotos dos imoveis. TEC-405, D2.

Basename distinto de tudo em `tests/unit/`. Nenhum teste abre socket: a rede e
um `httpx.MockTransport` e o DNS e um resolvedor falso.
"""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select, text

from mobia.app.config import Settings
from mobia.domain.catalogo import cadastro
from mobia.domain.catalogo.cadastro import como_api
from mobia.domain.catalogo.models import Imovel
from mobia.domain.midia.armazem import ArmazemLocal
from mobia.infra.db import engine_de, get_sessionmaker
from mobia.workers.jobs import verificar_fotos as modulo
from mobia.workers.jobs.verificar_fotos import verificar_fotos
from mobia.workers.main import WorkerSettings

BOA = "https://img.exemplo.com/boa.jpg"
QUEBRADA = "https://img.exemplo.com/quebrada.jpg"

# O Postgres guarda a chave bigint do lock consultivo partida em classid/objid, e
# `pg_locks` e do cluster: cada worker xdist usa um banco no mesmo servidor.
_CHAVE = modulo._CHAVE_DO_LOCK

Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


def _handler_padrao(requisicao: httpx.Request) -> httpx.Response:
    if requisicao.url.path.endswith("quebrada.jpg"):
        return httpx.Response(404)
    return httpx.Response(200, headers={"Content-Type": "image/jpeg"})


async def _resolvedor(host: str, porta: int) -> list[str]:
    return ["93.184.216.34"]


async def _criar(session: Any, codigo: str, fotos: list[str]) -> uuid.UUID:
    imovel = await cadastro.criar(
        session,
        campos={
            "codigo": codigo,
            "titulo": "Apartamento com foto",
            "descricao": "Para o teste da varredura de fotos.",
            "tipo": "APARTAMENTO",
            "operacao": "VENDA",
            "status": "DISPONIVEL",
            "precoVenda": 50_000_000,
            "bairro": "Centro",
            "cidade": "Florianopolis",
            "uf": "SC",
            "areaUtilM2": 60,
            "quartos": 2,
            "suites": 1,
            "banheiros": 1,
            "vagas": 1,
            "caracteristicas": [],
            "fotos": fotos,
        },
    )
    await session.commit()
    return imovel.id


async def _ler(identificador: uuid.UUID) -> Imovel:
    async with get_sessionmaker()() as leitura:
        imovel = await leitura.scalar(
            select(Imovel)
            .where(Imovel.id == identificador)
            .execution_options(populate_existing=True)
        )
    assert imovel is not None
    return imovel


async def _sql(comando: str, **parametros: object) -> None:
    async with get_sessionmaker()() as escrita:
        await escrita.execute(text(comando), parametros)
        await escrita.commit()


def _ctx(tmp_path: Path, handler: Handler = _handler_padrao, **extra: object) -> dict[str, Any]:
    cliente = httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)
    return {
        "session_factory": get_sessionmaker(),
        "armazem": ArmazemLocal(tmp_path),
        "cliente_http_fotos": cliente,
        "resolvedor_dns": _resolvedor,
        **extra,
    }


async def test_imovel_nunca_verificado_e_gravado(session: Any, tmp_path: Path) -> None:
    identificador = await _criar(session, "AP-001", [BOA])

    gravados = await verificar_fotos(_ctx(tmp_path))

    assert gravados == 1
    imovel = await _ler(identificador)
    assert imovel.fotos_verificadas == [BOA]
    assert imovel.fotos_abrem is True
    assert imovel.fotos_verificadas_em is not None


async def test_foto_quebrada_grava_fotos_abrem_false_e_como_api_da_sem_foto(
    session: Any, tmp_path: Path
) -> None:
    identificador = await _criar(session, "AP-001", [QUEBRADA])

    assert await verificar_fotos(_ctx(tmp_path)) == 1

    imovel = await _ler(identificador)
    assert imovel.fotos_abrem is False
    assert como_api(imovel)["semFoto"] is True


async def test_imovel_sem_foto_nao_e_candidato(session: Any, tmp_path: Path) -> None:
    identificador = await _criar(session, "AP-001", [])

    assert await verificar_fotos(_ctx(tmp_path)) == 0

    imovel = await _ler(identificador)
    assert imovel.fotos_verificadas is None
    assert imovel.fotos_abrem is None
    assert imovel.fotos_verificadas_em is None


async def test_verificado_ha_menos_de_24h_nao_e_candidato(session: Any, tmp_path: Path) -> None:
    await _criar(session, "AP-001", [BOA])
    assert await verificar_fotos(_ctx(tmp_path)) == 1

    assert await verificar_fotos(_ctx(tmp_path)) == 0


async def test_verificado_ha_mais_de_24h_e_reverificado(session: Any, tmp_path: Path) -> None:
    identificador = await _criar(session, "AP-001", [BOA])
    assert await verificar_fotos(_ctx(tmp_path)) == 1
    velho = datetime.now(UTC) - timedelta(hours=25)
    await _sql(
        "UPDATE imoveis SET fotos_verificadas_em = :em WHERE id = :id",
        em=velho,
        id=identificador,
    )

    assert await verificar_fotos(_ctx(tmp_path)) == 1

    imovel = await _ler(identificador)
    assert imovel.fotos_verificadas_em is not None
    assert imovel.fotos_verificadas_em > velho + timedelta(hours=24)


async def test_lista_alterada_volta_a_ser_candidata(session: Any, tmp_path: Path) -> None:
    identificador = await _criar(session, "AP-001", [BOA])
    assert await verificar_fotos(_ctx(tmp_path)) == 1
    await _sql(
        "UPDATE imoveis SET fotos = ARRAY[:a, :b] WHERE id = :id",
        a=BOA,
        b=QUEBRADA,
        id=identificador,
    )

    assert await verificar_fotos(_ctx(tmp_path)) == 1

    imovel = await _ler(identificador)
    assert imovel.fotos_verificadas == [BOA, QUEBRADA]
    assert imovel.fotos_abrem is True


async def test_nao_toca_updated_at(session: Any, tmp_path: Path) -> None:
    identificador = await _criar(session, "AP-001", [BOA])
    antes = (await _ler(identificador)).updated_at

    assert await verificar_fotos(_ctx(tmp_path)) == 1

    # Mexer em `updated_at` marcaria o imovel como pendente de reindexacao.
    assert (await _ler(identificador)).updated_at == antes


async def test_respeita_o_limite_por_passagem(session: Any, tmp_path: Path) -> None:
    for numero in range(3):
        await _criar(session, f"AP-{numero:03d}", [BOA])

    assert await verificar_fotos(_ctx(tmp_path), limite=2) == 2
    assert await verificar_fotos(_ctx(tmp_path), limite=2) == 1


async def test_lista_trocada_durante_a_verificacao_nao_grava(session: Any, tmp_path: Path) -> None:
    identificador = await _criar(session, "AP-001", [BOA])

    async def trocar_no_meio(requisicao: httpx.Request) -> httpx.Response:
        await _sql(
            "UPDATE imoveis SET fotos = ARRAY[:nova] WHERE id = :id",
            nova="https://img.exemplo.com/outra.jpg",
            id=identificador,
        )
        return httpx.Response(200, headers={"Content-Type": "image/jpeg"})

    gravados = await verificar_fotos(_ctx(tmp_path, trocar_no_meio))

    # O veredito e sobre a lista que foi lida, e nao vale para a que a
    # substituiu: gravar aqui marcaria a lista nova com resultado da velha.
    assert gravados == 0
    assert (await _ler(identificador)).fotos_verificadas is None


async def test_prazo_estourado_nao_grava(session: Any, tmp_path: Path) -> None:
    identificador = await _criar(session, "AP-001", [BOA])

    async def lento(requisicao: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, headers={"Content-Type": "image/jpeg"})

    ctx = _ctx(tmp_path, lento, settings=Settings(fotos_verificacao_prazo_s=0.2))

    inicio = time.monotonic()
    gravados = await verificar_fotos(ctx)

    assert time.monotonic() - inicio < 1
    assert gravados == 0
    assert (await _ler(identificador)).fotos_verificadas is None


async def test_passagem_concorrente_sai_sem_fazer_nada(session: Any, tmp_path: Path) -> None:
    identificador = await _criar(session, "AP-001", [BOA])

    async with engine_de(get_sessionmaker()).connect() as outra:
        assert await outra.scalar(
            text("SELECT pg_try_advisory_lock(:chave)"), {"chave": modulo._CHAVE_DO_LOCK}
        )
        await outra.rollback()

        assert await verificar_fotos(_ctx(tmp_path)) == 0

        await outra.execute(
            text("SELECT pg_advisory_unlock(:chave)"), {"chave": modulo._CHAVE_DO_LOCK}
        )
        await outra.rollback()

    assert (await _ler(identificador)).fotos_verificadas is None


async def test_erro_do_armazem_num_imovel_nao_derruba_os_outros(
    session: Any, tmp_path: Path
) -> None:
    id_ruim = uuid.uuid4()
    foto_nossa = f"/api/v1/imoveis/{id_ruim}/fotos/{uuid.uuid4()}"
    ruim = await _criar(session, "AP-001", [foto_nossa])
    bom = await _criar(session, "AP-002", [BOA])

    class ArmazemQueFalha(ArmazemLocal):
        async def existe(self, chave: str) -> bool:
            raise ConnectionError("armazem fora do ar")

    ctx = _ctx(tmp_path)
    ctx["armazem"] = ArmazemQueFalha(tmp_path)

    assert await verificar_fotos(ctx) == 1

    # Quem falhou continua pendente: gravar "quebrada" por erro de infra
    # esconderia um imovel bom da vitrine.
    assert (await _ler(ruim)).fotos_verificadas is None
    assert (await _ler(bom)).fotos_abrem is True


async def test_erro_na_gravacao_de_um_imovel_nao_derruba_os_outros(
    session: Any, tmp_path: Path
) -> None:
    ruim = await _criar(session, "AP-001", [QUEBRADA])
    bom = await _criar(session, "AP-002", [BOA])
    fabrica = get_sessionmaker()

    class FabricaQueFalha:
        """Falha so a sessao de gravacao do imovel ruim, como um WinError 64."""

        def __getattr__(self, nome: str) -> Any:
            return getattr(fabrica, nome)

        def __call__(self) -> Any:
            sessao = fabrica()
            executar = sessao.execute

            async def execute(comando: Any, parametros: Any = None, *a: Any, **k: Any) -> Any:
                if isinstance(parametros, dict) and parametros.get("id") == ruim:
                    raise ConnectionResetError("WinError 64")
                return await executar(comando, parametros, *a, **k)

            sessao.execute = execute  # type: ignore[method-assign]
            return sessao

    ctx = _ctx(tmp_path)
    ctx["session_factory"] = FabricaQueFalha()

    assert await verificar_fotos(ctx) == 1

    assert (await _ler(ruim)).fotos_verificadas is None
    assert (await _ler(bom)).fotos_abrem is True
    # A passagem terminou inteira: o lock consultivo foi solto.
    async with get_sessionmaker()() as leitura:
        vivos = await leitura.scalar(
            text(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"
                " AND database = (SELECT oid FROM pg_database"
                "                  WHERE datname = current_database())"
                " AND classid = :classe AND objid = :objeto AND objsubid = 1"
            ),
            {"classe": (_CHAVE >> 32) & 0xFFFFFFFF, "objeto": _CHAVE & 0xFFFFFFFF},
        )
    assert vivos == 0


async def test_imovel_que_sempre_falha_nao_bloqueia_os_outros(session: Any, tmp_path: Path) -> None:
    foto_nossa = f"/api/v1/imoveis/{uuid.uuid4()}/fotos/{uuid.uuid4()}"
    ruim = await _criar(session, "AP-001", [foto_nossa])
    bom = await _criar(session, "AP-002", [BOA])

    class ArmazemQueFalha(ArmazemLocal):
        async def existe(self, chave: str) -> bool:
            raise PermissionError("403 sem s3:ListBucket")

    ctx = _ctx(tmp_path)
    ctx["armazem"] = ArmazemQueFalha(tmp_path)

    # Os ids sao aleatorios, entao o desempate por id nao ordena os dois: o bom
    # ganha uma tentativa antiga para o ruim, nunca tentado, vir primeiro.
    await _sql(
        "UPDATE imoveis SET fotos_verificadas_em = :em WHERE id = :id",
        em=datetime.now(UTC) - timedelta(days=2),
        id=bom,
    )

    assert await verificar_fotos(ctx, limite=1) == 0
    tentado = await _ler(ruim)
    assert tentado.fotos_verificadas_em is not None
    assert tentado.fotos_verificadas is None

    # Agora o ruim foi tentado, e o nunca tentado passa na frente dele.
    assert await verificar_fotos(ctx, limite=1) == 1
    assert (await _ler(bom)).fotos_abrem is True


def test_cron_registrado_sem_timeout_proprio() -> None:
    agendados = [
        job
        for job in WorkerSettings.cron_jobs
        if getattr(job.coroutine, "__name__", None) == verificar_fotos.__name__
    ]
    assert len(agendados) == 1
    assert agendados[0].timeout_s is None
    nomes = {
        getattr(funcao, "name", None) or getattr(funcao, "__name__", None)
        for funcao in WorkerSettings.functions
    }
    assert "verificar_fotos" in nomes
