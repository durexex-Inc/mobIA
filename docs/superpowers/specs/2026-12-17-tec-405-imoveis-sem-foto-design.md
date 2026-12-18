# TEC-405 — Sinalizar imóveis sem foto na listagem do painel

**Card:** [TEC-405](https://eduardodurieuxlopes.atlassian.net/browse/TEC-405) · épico TEC-308 · Could
**Irmã:** TEC-406 (filtro "sem foto"), que usa o mesmo estado que esta card grava.

## Intenção

O administrador que cuida do catálogo quer bater o olho na listagem de `/admin/imoveis` e saber quais cadastros ainda precisam de foto, sem abrir um por um. "Sem foto" foi decidido na card (17/12/2026): imóvel **sem fotos cadastradas** ou cujas fotos **não abrem**. A leitura adotada para o caso misto é que o imóvel só conta como "sem foto" quando **nenhuma** foto abre.

**Decidido com o Eduardo em 17/12/2026:** o link quebrado é detectado no **backend**, que grava o estado no imóvel — e não no navegador. É o que permite à TEC-406 filtrar.

## Como é hoje

- `Imovel.fotos` é `ARRAY(Text)`, lista ordenada de URLs (`domain/catalogo/models.py::Imovel`). Dois tipos convivem:
  - **as nossas**, criadas pelo upload da TEC-335: `/api/v1/imoveis/{imovel_id}/fotos/{foto_id}`, com o arquivo no armazém de mídia sob `fotos-de-imoveis/{imovel_id}/{foto_id}.{jpg|png|webp}` (`domain/catalogo/fotos.py::chave_do_armazem`);
  - **URLs arbitrárias**, coladas no `PATCH` ou vindas da coluna `fotos` do CSV (`domain/catalogo/parser.py`), sem validação nenhuma de forma.
- Quatro escritores de `fotos`: `cadastro.criar`, `cadastro.editar`, a rota de upload (`api/routes/imoveis.py::enviar_foto`, via `cadastro.editar`) e a importação (`repositorio.sincronizar`, inclusive pelo caminho de corrida do `ON CONFLICT`).
- A listagem (`GET /api/v1/imoveis`, `cadastro.como_api`) já devolve `fotos`, mas a tela (`frontend/src/components/ListaDeImoveis.tsx`) não usa o campo.
- `ArmazemDeMidia` só tem `guardar`, `ler` e `apagar`. Não há como perguntar "existe?" sem baixar o arquivo.

## Abordagens consideradas

| | O que é | Por que sim / por que não |
|---|---|---|
| **A. Estado na linha + varredura (escolhida)** | Colunas novas no imóvel guardam o resultado da última verificação e qual lista foi verificada. Um cron do ARQ acha os imóveis pendentes e verifica. | Serve ao ícone e ao filtro da TEC-406. Nenhum escritor precisa lembrar de avisar. O preço: o ícone tem atraso (ver D2). |
| B. Verificar dentro da requisição | O `POST`/`PATCH`/upload só respondem depois de checar as fotos. | Salvar fica lento (até 15 fotos × timeout), e a importação de CSV grande fica inviável — ela precisaria de job de qualquer jeito. Descartada. |
| C. Estado por foto, em tabela própria | Uma linha por URL, com o resultado. | Permitiria dizer *qual* foto quebrou, mas a card só pergunta se *alguma* abre. Mais estrutura do que a necessidade. Descartada. |
| D. Só no navegador | A listagem tenta carregar as imagens. | Não serve à TEC-406 e faz a listagem baixar todas as fotos. Descartada pelo Eduardo. |

## D1 — O estado: três colunas, e "sem foto" é derivado

Migration `0073_verificacao_das_fotos.py`, três colunas anuláveis em `imoveis`:

| coluna | tipo | significado |
|---|---|---|
| `fotos_verificadas` | `text[] NULL` | a lista de `fotos` **exatamente como estava** quando foi verificada |
| `fotos_abrem` | `boolean NULL` | `true` se ao menos uma daquela lista abriu; `false` se nenhuma |
| `fotos_verificadas_em` | `timestamptz NULL` | quando foi a **última tentativa**, bem-sucedida ou não |

**"Sem foto" é calculado, nunca gravado:**

```
sem_foto = cardinality(fotos) = 0
        OR (fotos_abrem IS FALSE AND fotos_verificadas = fotos)
```

A segunda metade compara com a lista **atual**: se o admin trocou as fotos depois da última verificação, o resultado antigo não fala mais da lista de hoje e o imóvel não é marcado até a próxima verificação. Isso responde ao CA-06 sem nenhum escritor precisar zerar coluna — e é por isso que se guarda a lista, e não só um booleano.

Sem backfill: linha nova ou antiga nasce com as três nulas, e nula é pendente (D2). Imóvel com lista vazia é "sem foto" por definição e não precisa de verificação.

A função Python `sem_foto(imovel)` mora em `domain/catalogo/fotos.py`, ao lado da regra. A TEC-406 vai precisar da mesma expressão em SQL; esta card não a escreve, mas deixa o texto acima como fonte única, citado na docstring.

**`updated_at` não é tocado pela verificação.** O comentário em `Imovel.updated_at` diz que ele marca mudança do imóvel, e a `indexar_catalogo` usa `updated_at` como pré-filtro: bumpar a coluna reindexaria o catálogo inteiro uma vez por dia sem motivo.

## D2 — A pendência é derivada do estado, não avisada por quem escreve

**Divergência em relação ao que foi conversado.** Na conversa eu propus que toda escrita de `fotos` enfileirasse um job. Ao ler `workers/jobs/indexar_catalogo.py` achei a decisão contrária já tomada e justificada no repo (D2 da TEC-157): o caminho de corrida do `ON CONFLICT` não passa por quem "sabe" o que mudou, os imóveis antigos exigiriam backfill próprio, e um enfileiramento que falha não é retomado. Os quatro escritores de `fotos` acima reproduzem exatamente esse problema. Então o job é um **cron** que acha os pendentes sozinho, como a `indexar_catalogo`. Troca aprovada pelo Eduardo em 17/12/2026.

Job novo `workers/jobs/verificar_fotos.py`, cron **de minuto em minuto** (`second={0}`). Cada passagem:

1. Seleciona até `fotos_verificacao_limite_por_passagem` imóveis (config nova, padrão 20) com `cardinality(fotos) > 0` e:
   - `fotos_verificadas IS DISTINCT FROM fotos` (nunca verificado, ou a lista mudou), **ou**
   - `fotos_verificadas_em < now() - interval '24 hours'` (reverificação diária, para pegar link externo que quebrou depois).

   A ordem é `ORDER BY fotos_verificadas_em NULLS FIRST, id`: quem nunca foi tentado vem primeiro, depois quem foi tentado há mais tempo. Quando a verificação das fotos de um imóvel levanta (por exemplo, erro de credencial do armazém), grava-se só `fotos_verificadas_em`, com o mesmo compare-and-set, para quem falhou ir para o fim da fila (uma falha na própria gravação não deixa carimbo, e o imóvel é tentado de novo na passagem seguinte); sem isso, um imóvel de erro permanente voltaria ao topo em toda passagem e, com `limite` deles, nenhum outro seria verificado (achado da revisão final).
2. **Não segura lock de linha durante o HTTP.** A seleção é sem `FOR UPDATE`; cada imóvel é verificado fora de transação; e a gravação é compare-and-set:

   ```sql
   UPDATE imoveis SET fotos_verificadas = :lidas, fotos_abrem = :abrem, fotos_verificadas_em = clock_timestamp()
    WHERE id = :id AND fotos = :lidas
   ```

   Se o admin mexeu nas fotos durante a verificação, o `UPDATE` não pega linha, e a próxima passagem vê `fotos_verificadas IS DISTINCT FROM fotos` de novo. Segurar `FOR UPDATE` por até 15 × timeout bloquearia o `PATCH` do admin.
3. Duas passagens simultâneas são evitadas por lock consultivo (`pg_try_advisory_lock`), no molde da `indexar_catalogo`: se a anterior ainda roda, a nova sai sem fazer nada.

4. **A passagem tem prazo, e cabe no `job_timeout`.** O worker tem `job_timeout = 240` global (`workers/main.py`), e `test_nenhum_job_registra_teto_acima_do_job_timeout` impede um teto próprio maior. No pior caso sequencial, 20 imóveis × 15 fotos × 5 s seriam 1.500 s. Por isso (*decisão minha*):
   - os imóveis da passagem são verificados **em paralelo, até 5 ao mesmo tempo** (`asyncio.Semaphore`); as fotos de um mesmo imóvel continuam em ordem, parando na primeira que abre;
   - a passagem tem **prazo de 120 s**: imóvel que não terminou até lá é abandonado sem gravar nada e continua pendente para a próxima. Metade do `job_timeout`, para a passagem nunca ser cancelada pelo ARQ no meio de um `UPDATE`;
   - pior caso dentro do prazo: 5 em paralelo × 120 s / (15 × 5 s) = ~8 imóveis totalmente quebrados por passagem; no caso típico (primeira foto abre, em menos de 1 s) as 20 cabem em poucos segundos.

   O cron ocupa uma vaga do `max_jobs` do worker, disputada com `process_message`, enquanto roda — igual à `indexar_catalogo`. Com o prazo de 120 s e a saída imediata quando a passagem anterior ainda segura o lock, ele nunca ocupa mais de uma vaga.

Vazão: 20 por minuto dá 28.800 por dia no caso típico, folga larga para o catálogo de hoje e para a reverificação diária. Num catálogo com muitas fotos quebradas a vazão cai para ~8 por minuto, e o atraso do CA-06 cresce na mesma proporção.

**Atraso que o CA-06 aceita** (o "a confirmar" da card): foto nova ou removida reflete em **até ~1 minuto** (mais o tempo da fila, se houver muitos pendentes); link externo que quebrou depois de verificado reflete em **até ~24 horas**.

## D3 — Verificar uma foto

`domain/catalogo/verificacao_de_fotos.py` (novo). Para um imóvel, percorre `fotos` **em ordem e para na primeira que abre** — a pergunta é "alguma abre?", e na lista típica a primeira responde. Só um imóvel com tudo quebrado paga a lista inteira.

**Foto nossa** — casa com `^/api/v1/imoveis/{uuid}/fotos/{uuid}$`. O `imovel_id` vem da própria URL, não do imóvel em verificação (uma URL colada de outro imóvel aponta para o arquivo do outro). Abre se `armazem.existe(chave)` para alguma das três extensões.

- `ArmazemDeMidia` ganha `existe(chave) -> bool`: `Path.is_file()` no local; `head_object` no S3, com 404 → `False` e qualquer outro erro propagado.
- **A decisão cifrado/não cifrado não muda nada aqui**: existência não lê conteúdo.

**URL externa** — `http://` ou `https://`. Abre se responder 2xx com cara de imagem. *Decisão minha*, para não marcar como quebrada foto que abre num navegador — vários hosts recusam `HEAD` (403/404/405) e vários CDNs e buckets servem imagem como `application/octet-stream`:

- `HEAD` primeiro. Se vier 2xx com `Content-Type: image/*`, abre.
- **Qualquer outra resposta do `HEAD`** (outro status, ou 2xx com outro tipo) leva a um `GET` com `Range: bytes=0-15`, lendo no máximo 16 bytes do corpo. Abre se vier 2xx/206 e **ou** o `Content-Type` for `image/*`, **ou** os bytes casarem com uma assinatura de `fotos.py::detectar_formato` (JPEG, PNG, WebP). A mesma checagem por assinatura que o upload da TEC-335 já usa: `octet-stream` com bytes de JPEG é JPEG.
- Servidor que ignora `Range` e manda o corpo inteiro: só os 16 primeiros bytes são lidos e a conexão é fechada.
- `httpx.AsyncClient`, timeout total de **5 s** por foto.
- **Proteção contra SSRF, e é obrigatória**: a URL é escrita pelo admin ou pelo CSV, e o servidor vai acessá-la. Antes de cada requisição — e de **cada salto de redirecionamento**, que portanto é seguido à mão (`follow_redirects=False`, até **3** saltos) — o host é resolvido e **todo** endereço resolvido tem de ser `ipaddress.ip_address(...).is_global`. Qualquer endereço privado, loopback, link-local (inclui `169.254.169.254`), reservado ou multicast → quebrada, sem conectar. Porta fora de 80/443 → quebrada.
- **Risco aceito: DNS rebinding.** Entre a checagem e a conexão o nome pode passar a resolver para outro IP. Fechar isso exigiria fixar o IP na conexão com transporte próprio. Aceito porque só o ADMIN escreve `fotos` (`GERIR_CATALOGO`) e a resposta não é devolvida a ninguém — o servidor só olha status e `Content-Type`.

**Qualquer outra coisa** (outro esquema, caminho relativo que não é nosso, texto solto) → quebrada.

**Erro de rede conta como quebrada** — timeout, conexão recusada, DNS que não resolve, TLS inválido. *Decisão minha*: uma foto que o servidor não consegue abrir em 5 s também não abre para o lead. O custo é um falso positivo por instabilidade passageira, que a reverificação do dia seguinte desfaz.

## D4 — API

`cadastro.como_api` ganha `"semFoto": sem_foto(imovel)`. Vale para a listagem e para `GET /{id}`, que usam a mesma função. O `PATCH`/`POST` também respondem com ele — logo depois de mexer nas fotos o valor reflete só a regra da lista vazia, porque a lista nova ainda não foi verificada (D1).

As três colunas de verificação **não** vão para a API: são detalhe de implementação, e `semFoto` é a única pergunta que a tela faz.

## D5 — Tela

`ListaDeImoveis` ganha uma coluna **antes de "Código"**, cabeçalho **"Foto"** (*decisão minha* — curto, e a coluna é estreita). Nas linhas com `semFoto`, um ícone SVG de "imagem cortada" no estilo dos que já existem no componente (traço `currentColor`, 1.75), com:

- `aria-hidden` no SVG, e o texto **"Imóvel sem foto"** num `<span>` visualmente oculto, para leitor de tela (CA-05);
- `title="Imóvel sem foto"` no elemento, para o mouse (CA-05).

Linhas com foto: célula vazia. O tipo `Imovel` de `frontend/src/lib/imoveis.ts` ganha `semFoto: boolean`.

## Critérios de aceite

| CA | Como fica |
|---|---|
| CA-01 lista vazia | `cardinality(fotos) = 0` → `semFoto`; ícone. Teste unitário de `sem_foto` e teste da tela. |
| CA-02 link quebrado | Verificação marca `fotos_abrem = false`; `semFoto` quando a lista é a mesma verificada. Testes da verificação com `ArmazemLocal` e `httpx.MockTransport`. |
| CA-03 negativo | Uma foto que abre basta. Teste com a primeira quebrada e a segunda boa. |
| CA-04 todos os status | `sem_foto` não olha status; teste parametrizado pelos cinco. |
| CA-05 acessibilidade | Texto oculto + `title`. Teste da tela por `getByText`/`getByTitle`. |
| CA-06 consistência | Lista alterada depois da verificação não é marcada; compare-and-set não grava resultado velho. Teste de integração com a corrida. O atraso é o da D2. |

## Fora de escopo e lacunas

- **Filtro "sem foto"** é a TEC-406. Ela reutiliza D1 e precisa escrever a expressão em SQL.
- **A vitrine pública quebra URL externa — defeito anterior a esta card.** `api/routes/portal.py::_fotos_publicas` supõe que toda foto é nossa e reescreve pela última parte da URL; uma URL de CSV sai como um caminho do portal que não existe. Não é corrigido aqui; vai como lacuna no comentário da card.
- **O agente continua mandando `fotos[0]` ao lead mesmo se estiver quebrada** (`domain/agente/ferramenta_de_busca.py`). A card diz que o que vai ao lead não muda.
- Foto parcialmente quebrada (algumas abrem, outras não) não é sinalizada, pela regra da card.
- Sem métrica nova.

## O que fica para quem implementa

Nomes internos de funções, estrutura dos testes, os dublês de `ArmazemDeMidia` nos testes que precisem ganhar `existe` para o mypy (há um em `tests/integration/test_anonimizacao.py`), o desenho exato do ícone, e onde exatamente a config nova mora em `app/config.py` (junto de `indexacao_limite_por_passagem`).
