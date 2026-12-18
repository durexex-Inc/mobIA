# TEC-405 — Imóveis sem foto: plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** a listagem de `/admin/imoveis` mostra um ícone nos imóveis sem foto — lista vazia ou nenhuma foto que abra —, com o estado verificado por um cron e gravado no imóvel.

**Architecture:** três colunas novas em `imoveis` guardam a última verificação; `semFoto` é derivado delas e da lista atual. Um cron do ARQ, de minuto em minuto, acha os pendentes pelo estado da linha (molde da `indexar_catalogo`), verifica fora de transação e grava por compare-and-set. A tela lê `semFoto` da API.

**Tech Stack:** Python 3.13, FastAPI, SQLAlchemy async, Alembic, ARQ, httpx; Next.js + Vitest.

**Spec:** `docs/superpowers/specs/2026-12-17-tec-405-imoveis-sem-foto-design.md`

## Global Constraints

- Comentários e docstrings em `src/` e `tests/` em português **sem acento**; texto que o admin vê, **com acento** ("Foto", "Imóvel sem foto").
- Código se cita em `.md` por âncora `arquivo.py::Nome`, nunca por número de linha (`comentarios_tocados.py --checar` reprova).
- Basename de teste não pode repetir entre `tests/unit` e `tests/integration` (aborta a coleta inteira).
- `updated_at` do imóvel **não** é tocado pela verificação.
- Sem `timeout` próprio no registro do cron: roda sob `job_timeout = 240`.
- Gates antes de cada commit: `ruff check src tests alembic evals scripts`, `ruff format --check src tests alembic evals scripts`, `mypy` (sem argumento), sem pipe no comando.
- Commits: `tipo(TEC-405): o que passou a ser verdade`, sem acento no assunto.

## Review Focus

1. **URL que redireciona para endereço interno** (`http://exemplo.com` → 302 → `http://127.0.0.1/`): tem de ser quebrada sem conectar no destino. → teste na Task 3.
2. **Host que resolve para vários IPs, um deles privado**: quebrada (todo IP resolvido tem de ser global). → teste na Task 3.
3. **Admin troca as fotos durante a verificação**: o resultado velho não pode ser gravado. → teste na Task 4.
4. **Servidor que ignora `Range` e manda 5 MB**: só 16 bytes são lidos. → teste na Task 3 (corpo grande via `MockTransport`, asserção de que a verificação termina e abre).
5. **Uma foto que pendura além do prazo da passagem**: a passagem termina em até `prazo` e não grava aquele imóvel. → teste na Task 4.

---

### Task 1: Colunas, regra `sem_foto` e `semFoto` na API

**Files:**
- Create: `alembic/versions/0073_verificacao_das_fotos.py`
- Modify: `src/mobia/domain/catalogo/models.py` (classe `Imovel`, depois de `fotos`)
- Modify: `src/mobia/domain/catalogo/fotos.py` (função nova)
- Modify: `src/mobia/domain/catalogo/cadastro.py::como_api`
- Test: `tests/unit/test_regra_do_sem_foto.py`

**Interfaces:**
- Produces: `Imovel.fotos_verificadas: Mapped[list[str] | None]` (`ARRAY(Text)`, nullable), `Imovel.fotos_abrem: Mapped[bool | None]`, `Imovel.fotos_verificadas_em: Mapped[datetime | None]` (`DateTime(timezone=True)`); `fotos.sem_foto(fotos: Sequence[str], fotos_verificadas: Sequence[str] | None, fotos_abrem: bool | None) -> bool`; chave `"semFoto"` em `como_api`.

- [ ] **Step 1: Write the failing test** em `tests/unit/test_regra_do_sem_foto.py`:

```python
def test_lista_vazia_e_sem_foto(): assert sem_foto([], None, None) is True
def test_lista_vazia_ignora_verificacao_antiga(): assert sem_foto([], ["/a"], True) is True
def test_nunca_verificada_nao_marca(): assert sem_foto(["/a"], None, None) is False
def test_verificada_e_nenhuma_abre(): assert sem_foto(["/a", "/b"], ["/a", "/b"], False) is True
def test_verificada_e_alguma_abre(): assert sem_foto(["/a"], ["/a"], True) is False
def test_lista_mudou_depois_da_verificacao_nao_marca():
    assert sem_foto(["/a", "/c"], ["/a", "/b"], False) is False
def test_ordem_diferente_conta_como_lista_mudada():
    assert sem_foto(["/b", "/a"], ["/a", "/b"], False) is False

@pytest.mark.parametrize("status", ["DISPONIVEL", "RESERVADO", "VENDIDO", "ALUGADO", "INATIVO"])
def test_como_api_devolve_sem_foto_em_todo_status(status):
    # Imovel em memoria (sem banco), fotos=[] -> corpo["semFoto"] is True
    ...
def test_como_api_nao_expoe_as_colunas_de_verificacao():
    # nenhuma chave "fotosVerificadas", "fotosAbrem", "fotosVerificadasEm" no corpo
    ...
```

- [ ] **Step 2: Run** `./.venv/Scripts/python.exe -m pytest tests/unit/test_regra_do_sem_foto.py --tb=short` — Expected: FAIL (`ImportError: sem_foto`).

- [ ] **Step 3: Implement.** Migration `0073` (`down_revision` = revisão da `0072`): `add_column` das três, todas `nullable=True`, sem default, sem backfill; `downgrade` remove as três. Colunas no modelo com comentário do porquê (D1). `sem_foto`: `not fotos or (fotos_abrem is False and fotos_verificadas is not None and list(fotos_verificadas) == list(fotos))`; docstring cita a expressão SQL da D1 como fonte para a TEC-406. `como_api` acrescenta `corpo["semFoto"] = sem_foto(imovel.fotos, imovel.fotos_verificadas, imovel.fotos_abrem)`.

- [ ] **Step 4: Run** o arquivo de novo — Expected: PASS. Depois `./.venv/Scripts/python.exe -m pytest tests/integration -k "catalogo or imove" --tb=short` (com `docker compose` de pé) — Expected: PASS, migration aplicada pelos workers de teste.

- [ ] **Step 5: Gates e commit** — `feat(TEC-405): imovel ganha estado da verificacao de fotos e semFoto na API`.

---

### Task 2: `ArmazemDeMidia.existe`

**Files:**
- Modify: `src/mobia/domain/midia/armazem.py` (Protocol, `ArmazemLocal`, `ArmazemS3`)
- Modify: dublês da porta que o mypy apontar (ao menos `tests/integration/test_anonimizacao.py`)
- Test: `tests/unit/test_armazem_existe.py`

**Interfaces:**
- Produces: `async def existe(self, chave: str) -> bool` nos três.

- [ ] **Step 1: Write the failing test**, no molde de `tests/unit/test_armazem_apagar.py` (cliente S3 falso injetado por `cliente=`):
  - `test_local_existe_depois_de_guardar` → `True`; `test_local_nao_existe` → `False`; `test_local_existe_recusa_chave_que_sai_do_diretorio` → `ValueError`;
  - `test_s3_existe_usa_head_object` (falso registra `head_object(Bucket, Key)`, devolve `{}`) → `True`;
  - `test_s3_404_e_nao_existe` (falso levanta `botocore.exceptions.ClientError({"Error": {"Code": "404"}}, "HeadObject")`) → `False`;
  - `test_s3_outro_erro_propaga` (código `"403"`) → `pytest.raises(ClientError)`.

- [ ] **Step 2: Run** — Expected: FAIL (`AttributeError: existe`).
- [ ] **Step 3: Implement.** Local: `self._caminho(chave).is_file()` em `asyncio.to_thread`. S3: `head_object`; `ClientError` com `Error.Code` em `{"404", "NoSuchKey", "NotFound"}` → `False`, demais re-levanta.
- [ ] **Step 4: Run** o arquivo e `./.venv/Scripts/python.exe -m mypy` — Expected: PASS e mypy limpo.
- [ ] **Step 5: Gates e commit** — `feat(TEC-405): armazem de midia responde se uma chave existe`.

---

### Task 3: Verificar se alguma foto abre

**Files:**
- Create: `src/mobia/domain/catalogo/verificacao_de_fotos.py`
- Test: `tests/unit/test_verificacao_de_fotos.py`

**Interfaces:**
- Consumes: `ArmazemDeMidia.existe` (Task 2); `fotos.chave_do_armazem`, `fotos.detectar_formato`.
- Produces:
  - `Resolvedor = Callable[[str, int], Awaitable[list[str]]]` (host, porta → IPs em texto);
  - `async def resolver_dns(host: str, porta: int) -> list[str]` (via `asyncio.get_running_loop().getaddrinfo`);
  - `async def alguma_abre(fotos: Sequence[str], *, armazem: ArmazemDeMidia, cliente: httpx.AsyncClient, resolver: Resolvedor = resolver_dns) -> bool`;
  - constantes `TIMEOUT_POR_FOTO_S = 5.0`, `MAX_REDIRECIONAMENTOS = 3`, `PORTAS_PERMITIDAS = frozenset({80, 443})`, `BYTES_LIDOS_NO_GET = 16`.

- [ ] **Step 1: Write the failing tests.** Fixtures: `ArmazemLocal(tmp_path)`; `httpx.AsyncClient(transport=httpx.MockTransport(handler))`; resolvedor falso `{"img.exemplo.com": ["93.184.216.34"], "interno.exemplo.com": ["10.0.0.5"], "misto.exemplo.com": ["93.184.216.34", "192.168.0.1"]}`. `JPEG = b"\xff\xd8\xff" + b"\x00" * 13`. Casos (cada um um teste):

| teste | entrada | esperado |
|---|---|---|
| `test_lista_vazia_nao_abre` | `[]` | `False` |
| `test_foto_nossa_que_existe_abre` | `/api/v1/imoveis/{A}/fotos/{F}` com `fotos-de-imoveis/{A}/{F}.png` guardado | `True` |
| `test_foto_nossa_usa_o_id_da_url_e_nao_outro` | URL aponta imóvel A, arquivo só sob B | `False` |
| `test_foto_nossa_sem_arquivo_nao_abre` | URL nossa, armazém vazio | `False` |
| `test_externa_head_com_image_abre` | HEAD 200 `image/jpeg` | `True`, e o handler não viu GET |
| `test_externa_head_403_cai_no_get_com_range` | HEAD 403; GET 206 `image/png` | `True`, GET levou `Range: bytes=0-15` |
| `test_externa_octet_stream_com_bytes_de_jpeg_abre` | HEAD 200 `application/octet-stream`; GET 200 octet-stream corpo `JPEG` | `True` |
| `test_externa_octet_stream_com_html_nao_abre` | GET 200 octet-stream corpo `b"<html>..."` | `False` |
| `test_externa_404_nos_dois_nao_abre` | HEAD 404; GET 404 | `False` |
| `test_servidor_que_ignora_range_le_so_16_bytes` | GET 200 `image/jpeg`, corpo `JPEG + b"x" * 5_000_000` em stream | `True` |
| `test_host_privado_nao_conecta` | `http://interno.exemplo.com/a.jpg` | `False`, handler nunca chamado |
| `test_host_com_um_ip_privado_entre_varios_nao_conecta` | `misto.exemplo.com` | `False`, handler nunca chamado |
| `test_ip_literal_de_metadados_nao_conecta` | `http://169.254.169.254/x` | `False`, handler nunca chamado |
| `test_redirecionamento_para_interno_nao_segue` | HEAD 302 `Location: http://interno.exemplo.com/a.jpg` | `False`, só uma requisição |
| `test_redirecionamento_valido_e_seguido` | HEAD 301 → `https://img.exemplo.com/b.jpg` → HEAD 200 image | `True` |
| `test_mais_de_tres_redirecionamentos_nao_abre` | 4 saltos | `False` |
| `test_porta_fora_de_80_443_nao_conecta` | `http://img.exemplo.com:6380/a` | `False` |
| `test_esquema_que_nao_e_http_nao_abre` | `ftp://img.exemplo.com/a.jpg`, `"foto.jpg"` | `False` |
| `test_timeout_conta_como_quebrada` | handler levanta `httpx.ConnectTimeout` | `False` |
| `test_dns_que_falha_conta_como_quebrada` | resolvedor levanta `socket.gaierror` | `False` |
| `test_primeira_quebrada_segunda_boa_abre` | `[quebrada, boa]` | `True` |
| `test_para_na_primeira_que_abre` | `[boa, outra]` | `True`, handler viu só a primeira |

- [ ] **Step 2: Run** `./.venv/Scripts/python.exe -m pytest tests/unit/test_verificacao_de_fotos.py --tb=short` — Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement** conforme D3 do desenho. Decisões que o teste não fixa:
  - Foto nossa casa por regex `^/api/v1/imoveis/(?P<imovel>[0-9a-f-]{36})/fotos/(?P<foto>[0-9a-f-]{36})$`; tenta `jpg`, `png`, `webp`.
  - Cada foto externa roda sob `asyncio.timeout(TIMEOUT_POR_FOTO_S)`; qualquer `httpx.HTTPError`, `OSError`, `TimeoutError` ou `ValueError` vira `False` para aquela foto.
  - Requisições com `follow_redirects=False`; o laço de saltos valida esquema, porta e resolução a cada URL (relativa resolvida contra a anterior com `httpx.URL.join`).
  - IP literal no host é checado direto, sem resolver. Regra: `ipaddress.ip_address(ip).is_global`.
  - GET via `cliente.stream("GET", ..., headers={"Range": "bytes=0-15"})`, acumulando de `aiter_bytes()` até 16 bytes e saindo do bloco (fecha a conexão).
  - Docstring do módulo registra o risco aceito de DNS rebinding (D3).

- [ ] **Step 4: Run** — Expected: PASS (22 testes).
- [ ] **Step 5: Gates e commit** — `feat(TEC-405): verificacao de foto de imovel, com protecao contra SSRF`.

---

### Task 4: Cron `verificar_fotos`

**Files:**
- Create: `src/mobia/workers/jobs/verificar_fotos.py`
- Modify: `src/mobia/app/config.py` (junto de `indexacao_limite_por_passagem`)
- Modify: `src/mobia/workers/main.py` (import + `cron_jobs`)
- Test: `tests/integration/test_varredura_de_fotos.py`

**Interfaces:**
- Consumes: `alguma_abre`, `Resolvedor`, `resolver_dns` (Task 3); colunas da Task 1; `ctx["armazem"]`, `ctx["session_factory"]`, `ctx.get("settings")`.
- Produces: `async def verificar_fotos(ctx: dict[str, Any], limite: int | None = None) -> int` — devolve quantos imóveis foram **gravados**. Chaves opcionais de teste em `ctx`: `"cliente_http_fotos"` (`httpx.AsyncClient`) e `"resolvedor_dns"` (`Resolvedor`). Settings: `fotos_verificacao_limite_por_passagem: int = 20`, `fotos_verificacao_paralelismo: int = 5`, `fotos_verificacao_prazo_s: float = 120.0`.

- [ ] **Step 1: Write the failing tests** (fixtures de banco do repo — `banco_limpo` —, `ArmazemLocal(tmp_path)`, `MockTransport`, resolvedor falso como na Task 3; imóveis criados por `cadastro.criar`):
  - `test_imovel_nunca_verificado_e_gravado` → `fotos_verificadas == fotos`, `fotos_abrem is True`, `fotos_verificadas_em` não nulo, retorno `1`;
  - `test_foto_quebrada_grava_fotos_abrem_false_e_como_api_da_sem_foto`;
  - `test_imovel_sem_foto_nao_e_candidato` → retorno `0`, colunas nulas;
  - `test_verificado_ha_menos_de_24h_nao_e_candidato`; `test_verificado_ha_mais_de_24h_e_reverificado` (forçar `fotos_verificadas_em` por `UPDATE`);
  - `test_lista_alterada_volta_a_ser_candidata`;
  - `test_nao_toca_updated_at`;
  - `test_respeita_o_limite_por_passagem` (3 pendentes, `limite=2` → retorno `2`);
  - `test_lista_trocada_durante_a_verificacao_nao_grava` — o handler do `MockTransport`, ao ser chamado, faz `UPDATE imoveis SET fotos = ...` por outra sessão; esperado: retorno `0` e `fotos_verificadas` nulo;
  - `test_prazo_estourado_nao_grava` — `settings` com `fotos_verificacao_prazo_s=0.2`, handler que dorme 1 s; esperado: a chamada volta em menos de 1 s, retorno `0`;
  - `test_passagem_concorrente_sai_sem_fazer_nada` — segurar `pg_try_advisory_lock(-4127876486944434336)` em outra conexão; retorno `0`;
  - `test_cron_registrado_sem_timeout_proprio` — `verificar_fotos` está em `WorkerSettings.cron_jobs`.

- [ ] **Step 2: Run** `./.venv/Scripts/python.exe -m pytest tests/integration/test_varredura_de_fotos.py --tb=short` — Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement** conforme D2 do desenho:
  - `_CHAVE_DO_LOCK = -4127876486944434336` (sha256 de `b"mobia.verificar_fotos"`, primeiros 8 bytes, com o comando no comentário como em `indexar_catalogo.py`); lock de sessão tomado e solto no molde de `indexar_catalogo.py::indexar_catalogo`.
  - Seleção em SQL cru, sem `FOR UPDATE`:

    ```sql
    SELECT id, fotos FROM imoveis
     WHERE cardinality(fotos) > 0
       AND (fotos_verificadas IS DISTINCT FROM fotos
            OR fotos_verificadas_em < now() - interval '24 hours')
     ORDER BY (fotos_verificadas IS DISTINCT FROM fotos) DESC, fotos_verificadas_em NULLS FIRST, id
     LIMIT :limite
    ```
  - Verificação com `asyncio.Semaphore(paralelismo)` e `asyncio.timeout(prazo)` envolvendo o `gather`; ao estourar, as tarefas são canceladas e só os resultados já gravados contam.
  - Gravação por imóvel, logo que o resultado sai, numa sessão curta própria: o `UPDATE ... WHERE id = :id AND fotos = :lidas` da D2; conta `rowcount == 1`.
  - Cliente httpx próprio (`ctx.get("cliente_http_fotos")` ou um `httpx.AsyncClient()` aberto e fechado na passagem).
  - `main.py`: `cron(verificar_fotos, second={0}, run_at_startup=False)` com comentário do porquê (molde dos vizinhos), sem `timeout`.
  - Log `structlog`: `verificacao_de_fotos_passagem` com `candidatos`, `gravados`, `prazo_estourado`.

- [ ] **Step 4: Run** o arquivo e `./.venv/Scripts/python.exe -m pytest tests/unit -k "worker or job_timeout" --tb=short` — Expected: PASS (inclusive `test_nenhum_job_registra_teto_acima_do_job_timeout`).
- [ ] **Step 5: Gates e commit** — `feat(TEC-405): cron verifica as fotos dos imoveis pendentes e grava o estado`.

---

### Task 5: Coluna "Foto" na listagem

**Files:**
- Modify: `frontend/src/lib/imoveis.ts` (tipo `Imovel`: `semFoto: boolean`)
- Modify: `frontend/src/components/ListaDeImoveis.tsx`
- Modify: fixtures de `Imovel` em testes que o `tsc` apontar (ex.: `ListaDeImoveis.test.tsx`, `EdicaoDeImovel.test.tsx`, `admin/imoveis/*/page.test.tsx`) — acrescentar `semFoto: false`
- Test: `frontend/src/components/ListaDeImoveis.test.tsx`

- [ ] **Step 1: Write the failing tests** em `ListaDeImoveis.test.tsx`:
  - `it('tem a coluna Foto antes de Código')` — os `columnheader` em ordem começam por `['Foto', 'Código', ...]`;
  - `it('mostra o ícone de sem foto com texto para leitor de tela e title')` — `imovel({ semFoto: true })`; `getByText('Imóvel sem foto')` existe e `getByTitle('Imóvel sem foto')` existe;
  - `it('não marca imóvel com foto')` — `imovel({ semFoto: false })`; `queryByText('Imóvel sem foto')` é `null`;
  - `it.each(['DISPONIVEL','RESERVADO','VENDIDO','ALUGADO','INATIVO'])('marca sem foto em %s')`.
- [ ] **Step 2: Run** `cd frontend && npx vitest run --pool=threads src/components/ListaDeImoveis.test.tsx` — Expected: FAIL.
- [ ] **Step 3: Implement.** `<th scope="col">Foto</th>` antes de "Código"; célula com `<span title="Imóvel sem foto">` envolvendo SVG `aria-hidden` (imagem cortada: moldura + diagonal; traço `currentColor`, `strokeWidth="1.75"`, 18×18) e `<span className="sr-only">Imóvel sem foto</span>` (usar a classe utilitária de texto oculto que o projeto já tem; se não houver, criá-la no CSS global). Atualizar a docstring do componente citando a TEC-405.
- [ ] **Step 4: Run** `npx vitest run --pool=threads`, `npx tsc --noEmit`, `npm run lint` — Expected: tudo verde.
- [ ] **Step 5: Commit** — `feat(TEC-405): listagem do painel sinaliza imovel sem foto`.

---

### Task 6: Fechamento

- [ ] **Step 1:** os três gates Python, sem pipe.
- [ ] **Step 2:** suíte por blocos (`tests/unit`, `tests/integration`, `tests/features`) com `--tb=short`; anotar hash e resultado. Se cair com `CannotConnectNowError` em massa, é o banco (CLAUDE.md), não a branch.
- [ ] **Step 3:** `./.venv/Scripts/python.exe scripts/comentarios_tocados.py` e `--checar`; reler cada `ALTERADO`/`VIZINHO`/`PROSA` apontado.
- [ ] **Step 4:** `git push -u origin feat/tec-405-imoveis-sem-foto` e PR contra `main`.
- [ ] **Step 5:** comentário na TEC-405 (divergências: cron em vez de enfileiramento; decisões de D3/D2 marcadas "decisão minha"; lacunas: `_fotos_publicas` quebra URL externa, agente manda `fotos[0]` quebrada; atraso do CA-06) e mover para "Em análise".
