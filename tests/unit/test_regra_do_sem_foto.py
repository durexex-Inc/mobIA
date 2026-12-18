"""A regra `sem_foto` e o campo `semFoto` da API. TEC-405, D1 e D4."""

import uuid
from datetime import UTC, datetime

import pytest

from mobia.domain.catalogo.cadastro import como_api
from mobia.domain.catalogo.fotos import sem_foto
from mobia.domain.catalogo.models import Imovel


def test_lista_vazia_e_sem_foto() -> None:
    assert sem_foto([], None, None) is True


def test_lista_vazia_ignora_verificacao_antiga() -> None:
    assert sem_foto([], ["/a"], True) is True


def test_nunca_verificada_nao_marca() -> None:
    assert sem_foto(["/a"], None, None) is False


def test_verificada_e_nenhuma_abre() -> None:
    assert sem_foto(["/a", "/b"], ["/a", "/b"], False) is True


def test_verificada_e_alguma_abre() -> None:
    assert sem_foto(["/a"], ["/a"], True) is False


def test_lista_mudou_depois_da_verificacao_nao_marca() -> None:
    assert sem_foto(["/a", "/c"], ["/a", "/b"], False) is False


def test_ordem_diferente_conta_como_lista_mudada() -> None:
    assert sem_foto(["/b", "/a"], ["/a", "/b"], False) is False


def _imovel(status: str) -> Imovel:
    return Imovel(
        id=uuid.uuid4(),
        codigo="AP-1",
        titulo="Apartamento",
        descricao="Descricao",
        tipo="APARTAMENTO",
        operacao="VENDA",
        status=status,
        preco_venda=100_000_00,
        bairro="Centro",
        bairro_busca="centro",
        cidade="Sao Paulo",
        uf="SP",
        area_util_m2=50,
        quartos=1,
        suites=0,
        banheiros=1,
        vagas=0,
        caracteristicas=[],
        fotos=[],
        fotos_verificadas=["/a"],
        fotos_abrem=True,
        fotos_verificadas_em=datetime(2026, 12, 18, tzinfo=UTC),
        updated_at=datetime(2026, 12, 18, tzinfo=UTC),
    )


@pytest.mark.parametrize("status", ["DISPONIVEL", "RESERVADO", "VENDIDO", "ALUGADO", "INATIVO"])
def test_como_api_devolve_sem_foto_em_todo_status(status: str) -> None:
    assert como_api(_imovel(status))["semFoto"] is True


def test_como_api_nao_expoe_as_colunas_de_verificacao() -> None:
    corpo = como_api(_imovel("DISPONIVEL"))
    for chave in ("fotosVerificadas", "fotosAbrem", "fotosVerificadasEm"):
        assert chave not in corpo
