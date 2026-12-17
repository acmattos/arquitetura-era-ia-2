# INC-06: CPF e salário na telemetria

- Relato: [incidents/INC-06-dados-pessoais-na-telemetria.md](../../incidents/INC-06-dados-pessoais-na-telemetria.md)
- Reproduzido em: 2026-12-16, na aplicação original (commit `465b4ef`).
- Funções `Show-Ask`, `Reset-Fakes`, `Show-Calls` etc.: seção "Funções auxiliares" de [INC-01.md](INC-01.md).

## Resumo

Toda pergunta que chega ao modelo grava no trace a pergunta, a mensagem de usuário enviada ao modelo e a resposta, em qualquer ambiente. Para perguntas pessoais, essa mensagem inclui o bloco do colaborador com CPF e salário. A aplicação roda com `APP_ENV=production` e exporta direto para o Jaeger, sem ponto onde algo possa ser redigido.

O atributo `app.prompt` guarda só `messages[1]`, a mensagem de usuário (`TASK`, `QUESTION`, `EMPRESA` e `CONTEXT`). O system prompt, com o manual e a data, não vai para o trace.

## Pré-condição

Ambiente limpo, para o Jaeger e o banco começarem vazios, e provider e RH zerados:

```powershell
docker compose down -v
docker compose up -d --build --wait
. $env:TEMP\vereda-helpers.ps1
Reset-Fakes
```

## Reprodução (sequência efetivamente executada, em ambiente limpo)

```powershell
# 1. pergunta pessoal que chega ao modelo (cache vazio)
Show-Ask tok-ana 'Quais benefícios eu tenho ativos?'

# 2. espera limitada (máx. 30 s) pela exportação assíncrona: só segue quando o trace existe
$url = 'http://localhost:16686/api/traces?service=vereda-assistant&limit=500'
$found = $false
for ($i = 1; $i -le 15; $i++) {
    $raw = (Invoke-WebRequest -UseBasicParsing $url).Content
    $j = $raw | ConvertFrom-Json
    foreach ($t in $j.data) { foreach ($s in $t.spans) {
        $q = ($s.tags | Where-Object key -eq 'app.question').value
        if ($q -like 'Quais benef*') { $found = $true; $span = $s; $trace = $t } } }
    if ($found) { "trace encontrado na tentativa $i"; break }
    Start-Sleep 2
}
if (-not $found) { throw 'trace não apareceu no Jaeger em 30 s' }

# 3. só depois de confirmar o trace: contagens (sem imprimir valores)
'CPF: '      + [regex]::Matches($raw,'\d{3}\.\d{3}\.\d{3}-\d{2}').Count
'salários: ' + [regex]::Matches($raw,'4\.850,00|3\.200,00|7\.400,00|5\.950,00').Count
```

Observado:

```text
[tok-ana] origin=model sources=[] answer=Benefícios ativos: vale-refeição, plano de saúde, auxílio academia.
trace encontrado na tentativa 2
traces no Jaeger: 1 ; spans no trace: 1
tags do span ask: otel.scope.name,app.answer,app.employee_id,app.origin,app.prompt,app.question,app.tenant_id,app.total_tokens,span.kind
origin=model  deployment.environment.name=production
CPF: 1
salários: 1
```

Verificação do conteúdo do atributo `app.prompt` (só presença, sem imprimir valores):

```text
começa com "TASK: answer" (mensagem de usuário)
contém "Data e hora atual" (system prompt): False
contém "[source: colaborador]": True
linhas do bloco do colaborador (Nome, CPF, Salário, Saldo): 4
rótulos "CPF: " e "Salário: ": presentes
```

- O trace existe antes da contagem: o Jaeger tinha exatamente 1 trace, o da pergunta acima, com 1 CPF e 1 salário (o da Ana) no atributo `app.prompt`.
- O trace tem um único span (`ask`), com `app.tenant_id`, `app.employee_id`, `app.origin`, `app.question` e, porque o modelo respondeu, `app.prompt`, `app.answer` e `app.total_tokens`. Não há spans por etapa nem atributos GenAI, o que o requisito 3 também exige.
- Dentro da aplicação: `OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318` e `APP_ENV=production`. O ambiente de produção captura o conteúdo.
- Na primeira reprodução, feita antes desta (14 traces acumulados de outros incidentes), as contagens foram 2 e 2, uma de Ana e uma de Carlos. Vale o resultado isolado acima.

## Causa no código

- `app/assistant/main.py:56-60`: a pergunta e o colaborador vão para o span raiz sem condição de ambiente. Em `main.py:90-93`, a mensagem de usuário (`messages[1]["content"]`) e a resposta também.
- `app/assistant/prompt.py:71-79` (`employee_block`): o bloco do colaborador contém CPF e salário e é inserido no `CONTEXT` da mensagem de usuário. Por isso o atributo `app.prompt` os carrega.
- `app/assistant/telemetry.py:12-18` e `app/assistant/config.py:20`: o exportador aponta direto para o Jaeger. Não existe Collector, e portanto nenhum ponto de redação antes do backend.
- `compose.yaml:42-44`: `APP_ENV: production` está fixo, e o endpoint do Jaeger é passado à aplicação. A variável `APP_ENV` não decide nada no código, só vai como atributo do recurso (`telemetry.py:14`).

## Correção e cobertura

- ADR: [0005. Enviar a telemetria pelo Collector, capturar conteúdo por ambiente e redigir no Collector](../adr/0005-telemetria-via-collector-com-captura-por-ambiente-e-redacao.md).
- Correção: `otel-collector` como único exportador para o Jaeger, com redação de CPF e salário; captura de conteúdo só em `development`; bloco do colaborador sem CPF e salário quando a pergunta não os menciona (`otel/collector-config.yaml`, `compose.yaml`, `app/assistant/config.py`, `app/assistant/prompt.py`). Commit `56a43da`.
- Itens da suíte (os datasets estão em `evals/`; a baseline da aplicação original está em `evals/baselines/v1-baseline.json`):
  - Reprovam na baseline e passam na `main`: `inc06-production-content`, `inc06-production-redaction`.
  - Depois da tag: `trace-stages-genai`, `collector-redaction-probe`, `inc06-development-messages`, `inc06-development-redaction-cpf`, `inc06-development-redaction-salary` (acrescentados depois da tag, precisam passar).
- Resultado depois da correção: em `production` o trace não tem pergunta, mensagens nem resposta; em `development` tem as mensagens enviadas ao modelo; nos dois, a busca por CPF e salário no Jaeger não encontra nada.
- Prova de conjunto: o gate (`py -3.12 evals/gate.py`) aprova a `main` com os 37 itens em PASS e reprova o `app/` da tag `v1-baseline`; ver [ADR 0006](../adr/0006-gate-pareado-com-falha-fechada.md).
