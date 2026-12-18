"""`existe` nos dois adaptadores da porta. TEC-405.

A verificacao de fotos confere se o arquivo nosso ainda esta la sem baixa-lo:
`ler` traria o blob inteiro so para responder sim ou nao.
"""

from contextlib import asynccontextmanager
from typing import Any

import pytest
from botocore.exceptions import ClientError

from mobia.domain.midia.armazem import ArmazemLocal, ArmazemS3


async def test_local_existe_depois_de_guardar(tmp_path) -> None:
    armazem = ArmazemLocal(tmp_path)
    await armazem.guardar("midias/abc", b"dados")

    assert await armazem.existe("midias/abc") is True


async def test_local_nao_existe(tmp_path) -> None:
    assert await ArmazemLocal(tmp_path).existe("midias/nunca-existiu") is False


async def test_local_existe_recusa_chave_que_sai_do_diretorio(tmp_path) -> None:
    with pytest.raises(ValueError):
        await ArmazemLocal(tmp_path).existe("../fora")


class _ClienteS3Falso:
    def __init__(self, erro: Exception | None = None) -> None:
        self.consultados: list[tuple[str, str]] = []
        self._erro = erro

    async def head_object(self, *, Bucket: str, Key: str, **_: Any) -> dict:
        self.consultados.append((Bucket, Key))
        if self._erro is not None:
            raise self._erro
        return {}


def _armazem(falso: _ClienteS3Falso) -> ArmazemS3:
    @asynccontextmanager
    async def cliente():
        yield falso

    return ArmazemS3("meu-bucket", "sa-east-1", cliente=cliente)


def _erro_s3(codigo: str) -> ClientError:
    return ClientError({"Error": {"Code": codigo}}, "HeadObject")


async def test_s3_existe_usa_head_object() -> None:
    falso = _ClienteS3Falso()

    assert await _armazem(falso).existe("midias/abc") is True
    assert falso.consultados == [("meu-bucket", "midias/abc")]


async def test_s3_404_e_nao_existe() -> None:
    assert await _armazem(_ClienteS3Falso(_erro_s3("404"))).existe("midias/abc") is False


async def test_s3_outro_erro_propaga() -> None:
    # 403 e credencial ou politica quebrada, nao foto ausente: tratar como
    # "nao existe" marcaria todo imovel como sem foto por um problema nosso.
    with pytest.raises(ClientError):
        await _armazem(_ClienteS3Falso(_erro_s3("403"))).existe("midias/abc")
