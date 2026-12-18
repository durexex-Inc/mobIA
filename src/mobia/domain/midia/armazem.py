"""Onde o arquivo de midia mora. TEC-132, D1.

**O que chega aqui ja vem cifrado** (`encrypt_bytes`, AAD
`aad_de(message_id, "midia")`): a porta nao sabe cifrar e nao precisa. Um
bucket vazado, ou um diretorio copiado, entrega blobs que so a chave de
conteudo abre -- e a chave nao mora junto.
"""

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any, Protocol

from mobia.app.config import Settings


class ArmazemDeMidia(Protocol):
    async def guardar(self, chave: str, dados: bytes) -> None: ...

    async def ler(self, chave: str) -> bytes: ...

    # TEC-207, D1. Idempotente: apagar o que ja nao existe nao reprova -- a
    # anonimizacao apaga depois do commit, e um retry nao pode travar nisso.
    async def apagar(self, chave: str) -> None: ...

    # TEC-405. Responde sem baixar o blob: `ler` traria o arquivo inteiro so
    # para saber se ele esta la. Ausencia e `False`; erro de infraestrutura
    # propaga, para nao passar por "arquivo sumiu".
    async def existe(self, chave: str) -> bool: ...


class ArmazemLocal:
    """Diretorio no disco. O padrao de desenvolvimento e dos testes."""

    def __init__(self, diretorio: Path) -> None:
        self._raiz = diretorio.resolve()

    def _caminho(self, chave: str) -> Path:
        caminho = (self._raiz / chave).resolve()
        # A chave vem do proprio codigo (`chave_do_objeto`), mas a porta nao
        # confia nisso: um `..` escaparia do diretorio.
        if not caminho.is_relative_to(self._raiz):
            raise ValueError("chave fora do diretorio do armazem")
        return caminho

    async def guardar(self, chave: str, dados: bytes) -> None:
        caminho = self._caminho(chave)

        def _gravar() -> None:
            caminho.parent.mkdir(parents=True, exist_ok=True)
            caminho.write_bytes(dados)

        await asyncio.to_thread(_gravar)

    async def ler(self, chave: str) -> bytes:
        return await asyncio.to_thread(self._caminho(chave).read_bytes)

    async def apagar(self, chave: str) -> None:
        caminho = self._caminho(chave)
        await asyncio.to_thread(caminho.unlink, missing_ok=True)

    async def existe(self, chave: str) -> bool:
        return await asyncio.to_thread(self._caminho(chave).is_file)


class ArmazemS3:
    """S3, para producao. O bucket e as credenciais sao da TEC-219."""

    def __init__(
        self,
        bucket: str,
        regiao: str,
        *,
        cliente: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    ) -> None:
        self._bucket = bucket
        self._regiao = regiao
        self._cliente = cliente or self._cliente_aioboto3

    def _cliente_aioboto3(self) -> AbstractAsyncContextManager[Any]:
        import aioboto3  # import tardio: so quem liga o S3 paga o import

        return aioboto3.Session().client("s3", region_name=self._regiao)

    async def guardar(self, chave: str, dados: bytes) -> None:
        async with self._cliente() as s3:
            await s3.put_object(Bucket=self._bucket, Key=chave, Body=dados)

    async def ler(self, chave: str) -> bytes:
        async with self._cliente() as s3:
            resposta = await s3.get_object(Bucket=self._bucket, Key=chave)
            dados: bytes = await resposta["Body"].read()
            return dados

    async def apagar(self, chave: str) -> None:
        # O S3 responde 204 tambem para chave que nao existe: a idempotencia
        # da porta vem de graca.
        async with self._cliente() as s3:
            await s3.delete_object(Bucket=self._bucket, Key=chave)

    async def existe(self, chave: str) -> bool:
        from botocore.exceptions import ClientError  # tardio, como o aioboto3

        async with self._cliente() as s3:
            try:
                await s3.head_object(Bucket=self._bucket, Key=chave)
            except ClientError as erro:
                # HEAD nao tem corpo de erro: o S3 so devolve o status, que
                # o botocore expoe como "404" e nao como "NoSuchKey".
                if erro.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                    return False
                raise
            return True


def armazem_da_config(settings: Settings) -> ArmazemDeMidia:
    if settings.midia_armazem == "s3":
        return ArmazemS3(settings.midia_s3_bucket, settings.midia_s3_regiao)
    return ArmazemLocal(Path(settings.midia_diretorio))
