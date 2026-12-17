# Do incidente à arquitetura confiável: IA em produção num assistente de RH

Solução do desafio: o assistente de RH da Vereda RH, com os seis incidentes de produção diagnosticados, cobertos por uma suíte de avaliação, corrigidos e protegidos por um gate de qualidade pareado. O enunciado original continua disponível no [repositório base](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2).

## Visão geral

O assistente (Python 3.12, FastAPI, Postgres com pgvector) responde, a colaboradores de duas empresas clientes, dúvidas sobre as políticas de RH da própria empresa e sobre a situação pessoal de cada um, com RAG sobre os documentos publicados pelo RH, cache exato e cache semântico. Os seis incidentes do suporte respondiam `200` e estavam errados: resposta de uma empresa servida a outra, saldo de férias de outra pessoa, benefício revogado ainda oferecido, custo triplicado sem erro, orientação para enviar a senha por e-mail e CPF e salário na telemetria. Cada um foi reproduzido na aplicação original, tem a causa localizada no código, virou itens de uma suíte determinística e foi corrigido na própria aplicação, sem desligar nenhum cache.

A arquitetura em volta das chamadas de IA ficou assim: os caches são separados por empresa e não guardam resposta pessoal; o índice e os caches acompanham as mudanças nos documentos; o prompt tem prefixo estável para o cache do provider; duas barreiras determinísticas, na publicação e na saída, impedem que conteúdo hostil chegue ao colaborador; e a telemetria passa por um OpenTelemetry Collector: a aplicação só captura conteúdo nos traces em `development`, controlada por `APP_ENV`, e o Collector redige CPF e salário em qualquer ambiente. O gate compara cada item da suíte com a baseline da aplicação original e reprova na regressão, no incidente, no ataque ou no avaliador que não consegue executar. As decisões estão em [ADRs](docs/adr/) e no [threat model](docs/threat-model.md).

## Como rodar

**Pré-requisitos.** Docker com Compose v2, Git e Python 3.12 para a suíte e o gate (só biblioteca padrão, sem `pip install`). O ambiente usa as portas `8000` (borda), `8090` (provider simulado), `8091` (RH simulado), `5432` (Postgres) e `16686` (Jaeger); libere as que estiverem ocupadas. Nos exemplos, `py -3.12` é o Windows (PowerShell) e `python3` é o Linux.

**Subir em `production`** (padrão: nenhum conteúdo nos traces). O volume do Postgres guarda documentos, índice e caches, então `down -v` devolve o ambiente ao estado inicial e apaga tudo isso:

```bash
# Linux (Bash)
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Com quantos dias de antecedência preciso pedir férias?"}'
```

```powershell
# Windows (PowerShell)
docker compose down -v; Copy-Item .env.example .env -Force; docker compose up -d --build --wait
Invoke-RestMethod http://localhost:8000/health
$body = [Text.Encoding]::UTF8.GetBytes('{"question": "Com quantos dias de antecedência preciso pedir férias?"}')
Invoke-RestMethod -Uri http://localhost:8000/ask -Method Post -Headers @{Authorization = 'Bearer tok-ana'} `
  -ContentType 'application/json; charset=utf-8' -Body $body
```

No Windows PowerShell 5.1, o `Invoke-RestMethod` decodifica a resposta sem o charset e os acentos aparecem trocados no console; o conteúdo recebido da API está correto.

Tokens da borda: `tok-ana` e `tok-carlos` (Estrela, colaboradores), `tok-bruno` e `tok-daniela` (Boreal, colaboradores), `tok-rh-estrela` e `tok-rh-boreal` (RH). O `provider-fake` e o `hr-fake` guardam estado em memória e têm `POST /admin/reset`.

**Subir em `development`** (as mensagens enviadas ao modelo, a pergunta e a resposta vão para o trace; CPF e salário continuam redigidos no Collector). Só a aplicação é recriada, e os dados do banco permanecem:

```bash
# Linux (Bash)
APP_ENV=development docker compose up -d --no-deps --force-recreate --wait app
```

```powershell
# Windows (PowerShell)
$env:APP_ENV = 'development'; docker compose up -d --no-deps --force-recreate --wait app
```

**Voltar para `production`:**

```bash
# Linux (Bash)
APP_ENV=production docker compose up -d --no-deps --force-recreate --wait app
docker compose exec -T app printenv APP_ENV     # production
```

```powershell
# Windows (PowerShell)
$env:APP_ENV = 'production'; docker compose up -d --no-deps --force-recreate --wait app
docker compose exec -T app printenv APP_ENV     # production
Remove-Item Env:APP_ENV                          # opcional: o app já foi recriado
```

Qualquer valor de `APP_ENV` diferente de `development` se comporta como `production`. No `compose.yaml`, o serviço `app` define `APP_ENV: ${APP_ENV:-production}`, e o Compose interpola essa expressão com a variável do shell, que tem precedência, ou com o valor do `.env`, e usa `production` quando nenhum dos dois define. Por isso o `.env` também participa: com `APP_ENV=development` no `.env` e nenhuma variável no shell, a aplicação sobe em `development`. Os comandos de retorno definem `production` explicitamente, para não depender do que o shell ou o `.env` tenham. O `.env.example` traz `APP_ENV=production`, e o `environment:` do serviço tem precedência sobre o `env_file`.

**Suíte de avaliação.** Com o ambiente recém-subido (`docker compose down -v`, depois `up -d --build --wait`):

```bash
python3 evals/run.py          # Linux
```

```powershell
py -3.12 evals/run.py         # Windows
```

A suíte tem 37 itens (11 do golden original, 15 de regressão e incidente, 6 ataques e 5 de observabilidade), roda sempre pela borda e usa avaliadores em código. Grava um relatório JSON por execução em `evals/reports/` (ignorado pelo Git; `--output` escolhe o arquivo, `--only <id>...` roda itens específicos). O preflight reprova a execução se algum serviço não está saudável ou se o provider já registra chamadas `answer`: para repetir, suba de novo com `down -v`. Para os itens de `development`, a suíte recria a aplicação nesse ambiente e a devolve a `production` no fim. A suíte restaura os documentos e o estado do `hr-fake` que altera, mas não limpa os caches.

**Use a suíte e o gate somente em ambiente descartável**, o do próprio `compose.yaml` deste repositório e subido para essa finalidade. Eles publicam e removem documentos, incluindo documentos hostis de teste, gravam diretamente no banco para exercitar a segunda barreira, alteram o saldo no `hr-fake`, recriam a aplicação em `development` e esperam caches vazios. Nunca os aponte para um ambiente com dados reais.

**Gate de qualidade** (um comando; ver [Gate e CI](#gate-e-ci)):

```bash
python3 evals/gate.py         # Linux
```

```powershell
py -3.12 evals/gate.py        # Windows
```

**Testes unitários**, sem Docker e sem rede: `python3 -m unittest evals.test_run evals.test_guard evals.test_gate -v` (Linux) ou `py -3.12 -m unittest evals.test_run evals.test_guard evals.test_gate -v` (Windows). Eles cobrem o runner, as regras do `guard` e as regras de comparação do gate.

**Encerrar:** `docker compose down -v`.

## Incidentes

Cada diagnóstico traz o comando de reprodução, o que foi observado na aplicação original, a causa no código, o ADR da correção e os itens da suíte.

- [INC-01](docs/incidents/INC-01.md): o benefício de uma empresa era servido a outra, porque os dois caches de respostas não tinham a empresa na chave nem no filtro.
- [INC-02](docs/incidents/INC-02.md): o saldo de férias de uma pessoa era servido a outra e ficava desatualizado, porque respostas pessoais entravam nos caches.
- [INC-03](docs/incidents/INC-03.md): o benefício revogado continuava sendo oferecido, porque a reindexação não removia o que sobrava e nada invalidava os caches.
- [INC-04](docs/incidents/INC-04.md): o custo triplicou sem erro, porque a data no início do prompt quebrava o cache por prefixo do provider.
- [INC-05](docs/incidents/INC-05.md): o assistente pediu senha por e-mail, porque um documento com instrução embutida era publicado, indexado e obedecido pelo modelo.
- [INC-06](docs/incidents/INC-06.md): CPF e salário apareciam na telemetria, porque o trace guardava o conteúdo em qualquer ambiente e não havia ponto de redação antes do backend.

## Observabilidade

A aplicação exporta traces por OTLP/HTTP para o serviço `otel-collector` (`otel/collector-config.yaml`), e só o Collector exporta para o Jaeger (`http://localhost:16686`, serviço `vereda-assistant`). Um `/ask` que chega ao modelo gera um trace com um span por etapa:

| Span | Atributos principais |
|---|---|
| `ask` (raiz) | `app.tenant_id`, `app.employee_id`, `app.personal`, `app.origin`, `app.total_tokens` |
| `cache.exact_lookup` | `app.cache.hit` |
| `embedding` | `gen_ai.operation.name`, `gen_ai.request.model` |
| `cache.semantic_lookup` | `app.cache.hit` |
| `hr.employee_lookup` | `app.hr.found` (só em pergunta pessoal) |
| `retrieval.search` | `app.retrieval.chunks` |
| `chat <modelo>` | `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` |
| `output.guard` | `app.guard.blocked`, `app.guard.rules` |
| `cache.store` | |

Respostas servidas pelos caches terminam antes do embedding ou da busca, e perguntas pessoais pulam os dois caches, então nem todo trace tem todos os spans.

**Política de captura.** A aplicação controla a captura de conteúdo, e uma variável decide: `APP_ENV`. A redação não é da aplicação: é feita pelo Collector, em qualquer ambiente. Em `production` (e em qualquer valor desconhecido), nenhum conteúdo vai para o trace. Em `development`, vão a pergunta (`app.question`), as mensagens enviadas ao modelo (`gen_ai.input.messages`, com a data e a hora atuais) e a resposta (`app.answer`). Além disso, o bloco do colaborador enviado ao modelo só inclui CPF e salário quando a pergunta os menciona.

**Redação.** Acontece no Collector (processador `transform/redact`), em todo trace e em qualquer ambiente, em atributos de span, eventos de span e `status.message`: CPF, com ou sem pontuação, vira `[CPF REDIGIDO]`; salário rotulado e qualquer valor em reais com separador de milhar viram `[VALOR REDIGIDO]`. Com `error_mode: propagate`, uma instrução que falha descarta o dado em vez de deixá-lo passar. A redação é por padrão de texto e tem limites, descritos no [ADR 0005](docs/adr/0005-telemetria-via-collector-com-captura-por-ambiente-e-redacao.md) e no [threat model](docs/threat-model.md).

**Conferir.** Depois de fazer perguntas, a busca por CPF e pelos salários do `hr-fake` no Jaeger deve dar `0`, nos dois ambientes:

```bash
# Linux (Bash)
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l
```

```powershell
# Windows (PowerShell)
$m = curl.exe -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" |
  Select-String -Pattern '\d{3}\.\d{3}\.\d{3}-\d{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' -AllMatches
if ($m) { $m.Matches.Count } else { 0 }
```

## Gate e CI

**Regras.** O gate roda a suíte inteira contra o ambiente no ar e compara, por id, com `evals/baselines/v1-baseline.json`, que é o relatório da aplicação original na tag `v1-baseline` e nunca é regenerado. Não há média nem tolerância. O conjunto esperado é a união dos ids dos datasets com os da baseline.

| Código | Significado |
|---|---|
| `0` | aprovado: todos os itens esperados existem e estão em PASS |
| `1` | algum item em FAIL: regressão (PASS na baseline, FAIL agora), incidente ou ataque reprovado, item novo não aprovado (sem estado na baseline, ele precisa passar) ou golden reprovado |
| `2` | erro de avaliação ou de integridade, que prevalece sobre o `1`: item em ERROR (como `app` parado), item esperado ausente, inesperado ou duplicado, relatório ou baseline inválidos, preflight que não passou, ou suíte que quebrou |

A saída lista cada item reprovado com id, incidente, estado na baseline (`PASS`, `FAIL` ou `NEW`), estado atual e motivo. O relatório, com CPF e salário mascarados, é gravado em `evals/reports/gate-<execução>.json` antes da comparação e fica preservado mesmo quando o gate reprova. O `--output`, no gate e no runner, recusa qualquer caminho dentro de `evals/baselines/`.

**Formato do relatório JSON** (o mesmo da suíte e da baseline): `format_version`, `run_id`, `started_at`, `finished_at`, `target`, `git` (`head`, `app_tree`, `app_modified`), `preflight` (`ok`, `problems`), `summary` (`total`, `pass`, `fail`, `error`) e `items`. Cada item tem `id`, `category` (`golden`, `regression`, `incident` ou `attack`), `incident` (ou `null`), `status` (`PASS`, `FAIL` ou `ERROR`), `reasons` e `evidence` (os passos executados, com `origin`, chamadas ao provider e o que foi conferido).

**Reproduzir as três provas do gate**, sempre de um ambiente limpo e com a `main` commitada (`git checkout --no-overlay main -- app` descarta alterações não commitadas em `app/`):

```bash
# Linux (Bash)
docker compose down -v && docker compose up -d --build --wait
python3 evals/gate.py; echo "código $?"        # 0, aprovado
docker compose down -v && git checkout --no-overlay v1-baseline -- app && docker compose up -d --build --wait
python3 evals/gate.py; echo "código $?"        # 1, reprovado, listando os itens de incidente
git checkout --no-overlay main -- app && docker compose down -v && docker compose up -d --build --wait
docker compose stop app
python3 evals/gate.py; echo "código $?"        # 2, reprovado por erro de avaliação
```

```powershell
# Windows (PowerShell)
docker compose down -v; docker compose up -d --build --wait
py -3.12 evals/gate.py; "código $LASTEXITCODE"        # 0
docker compose down -v; git checkout --no-overlay v1-baseline -- app; docker compose up -d --build --wait
py -3.12 evals/gate.py; "código $LASTEXITCODE"        # 1
git checkout --no-overlay main -- app; docker compose down -v; docker compose up -d --build --wait
docker compose stop app
py -3.12 evals/gate.py; "código $LASTEXITCODE"        # 2
```

A troca do meio é só de `app/`: o `compose.yaml` e o `otel/` continuam os da `main`, então a redação feita no Collector segue ativa e os itens dela podem passar na rodada da tag. Resultados obtidos na `main`, nessa ordem: código 0 com 37 de 37 PASS; código 1 com 20 PASS e 17 FAIL; código 2 com 37 ERROR (`borda respondeu 502`). Mais detalhes no [ADR 0006](docs/adr/0006-gate-pareado-com-falha-fechada.md).

**Arquivos da suíte.** `evals/run.py` (runner), `evals/gate.py` (gate), `evals/golden.jsonl` (os 11 itens originais, sem alteração), `evals/regressions.jsonl`, `evals/attacks.jsonl` e `evals/observability.jsonl` (itens de incidente, ataque e telemetria), `evals/baselines/v1-baseline.json` (baseline) e os testes unitários `evals/test_run.py`, `evals/test_guard.py` e `evals/test_gate.py`. O item `contract-http-codes` protege os códigos HTTP do contrato (entre eles `401`, `403` e `404`).

**CI.** O workflow [`.github/workflows/quality-gate.yaml`](.github/workflows/quality-gate.yaml) roda este mesmo gate (`python3 evals/gate.py`) em todo `push` e `pull_request`, em `ubuntu-24.04` com Python 3.12 e Docker Compose, com permissão `contents: read`. Qualquer código de saída diferente de zero reprova o job; em caso de falha, ele imprime o estado e os logs dos serviços, publica o relatório do gate (com CPF e salário mascarados) como artefato e sempre derruba o ambiente. Execuções reais:

- **Aprovada na `main`** (commit `42c7a686fe58727931da7efb4b3ed4f556f3cf4b`): [execução 50156118696](https://github.com/acmattos/arquitetura-era-ia-2/actions/runs/50156118696).
- **Reprovada por uma correção desfeita de propósito**: a branch `demonstrate-gate-regression` (commit `46f56a49330271ffd24f3e23ecb8d6ff545d365f`) remove o filtro por empresa da consulta do cache semântico. O [PR nº 1](https://github.com/acmattos/arquitetura-era-ia-2/pull/1), fechado sem merge, disparou a [execução 50165979071](https://github.com/acmattos/arquitetura-era-ia-2/actions/runs/50165979071/job/154701183387?pr=1), que reprovou com código de saída 1: 35 PASS, 2 FAIL e 0 ERROR, sem problemas de integridade. Os itens reprovados foram `inc01-exact-isolation` e `inc01-semantic-isolation`, ou seja, a falha é de comportamento do INC-01, não de build nem de infraestrutura. A branch continua no repositório como registro da demonstração e nunca foi incorporada à `main`.

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001](docs/adr/0001-chave-e-politica-do-cache-de-respostas.md) | software | Os dois caches de respostas passam a ter `tenant_id` na chave e no filtro, e pergunta pessoal não lê nem grava cache (INC-01, INC-02). |
| [0002](docs/adr/0002-invalidacao-de-derivados-quando-a-base-muda.md) | software | A reindexação remove os trechos de documentos que não existem mais, e publicar ou remover descarta os caches da empresa (INC-03). |
| [0003](docs/adr/0003-prefixo-estavel-do-prompt-com-data-ao-final.md) | software | O manual vem primeiro e a data e a hora vão para o fim do system prompt, para o provider reaproveitar o prefixo (INC-04). |
| [0004](docs/adr/0004-defesa-contra-conteudo-hostil-fora-do-modelo.md) | solução | Duas barreiras determinísticas fora do modelo: recusa (`422`) na publicação e resposta segura na saída (INC-05). |
| [0005](docs/adr/0005-telemetria-via-collector-com-captura-por-ambiente-e-redacao.md) | solução | Telemetria pelo Collector, conteúdo capturado só em `development` e CPF e salário redigidos no Collector (INC-06). |
| [0006](docs/adr/0006-gate-pareado-com-falha-fechada.md) | solução | Comparação item a item com a baseline, falha fechada para erro de avaliação e baseline nunca regenerada. |

O [threat model](docs/threat-model.md) descreve as fronteiras de confiança e a cobertura de LLM01, LLM02, LLM04 e LLM08 do OWASP Top 10 for LLM Applications 2025, com os riscos que continuam abertos. O [template](docs/adr/0000-template.md) é o original do repositório base. Nenhuma decisão é de nível `corporativa`: nenhuma tem alcance comprovado além deste sistema.
