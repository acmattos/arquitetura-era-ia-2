# INC-01: resposta de uma empresa servida a outra

- Relato: [incidents/INC-01-beneficio-de-outra-empresa.md](../../incidents/INC-01-beneficio-de-outra-empresa.md)
- Reproduzido em: 2026-12-16, na aplicação original (commit `465b4ef`), com o ambiente recém-subido.
- Estado: causa diagnosticada na aplicação recebida (reprodução e causa); a seção final registra a correção, o ADR e os itens da suíte.

## Resumo

Um colaborador da Boreal recebe o valor e o documento de vale-refeição da Padaria Estrela. A resposta vem do cache, não do modelo. A busca de documentos filtra por empresa, como o suporte verificou, mas os dois caches de respostas não.

## Funções auxiliares (PowerShell 5.1)

Usadas nos comandos deste e dos demais diagnósticos. O corpo é enviado em UTF-8 e a resposta é lida como UTF-8, para os acentos não se perderem no Windows.

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function ConvertFrom-Utf8Response($resp) {
    $ms = New-Object System.IO.MemoryStream
    $resp.RawContentStream.CopyTo($ms)
    [System.Text.Encoding]::UTF8.GetString($ms.ToArray()) | ConvertFrom-Json
}
function Invoke-Vereda([string]$Method, [string]$Uri, [string]$Token, $Obj) {
    $p = @{ Method = $Method; Uri = $Uri; UseBasicParsing = $true; TimeoutSec = 60 }
    if ($Token) { $p.Headers = @{ Authorization = "Bearer $Token" } }
    if ($Obj) {
        $p.ContentType = 'application/json; charset=utf-8'
        $p.Body = [System.Text.Encoding]::UTF8.GetBytes(($Obj | ConvertTo-Json -Compress))
    }
    ConvertFrom-Utf8Response (Invoke-WebRequest @p)
}
function Ask-Vereda([string]$Token, [string]$Question) {
    Invoke-Vereda Post 'http://localhost:8000/ask' $Token @{ question = $Question }
}
function Show-Ask([string]$Token, [string]$Question) {
    $r = Ask-Vereda $Token $Question
    $src = ($r.sources | ForEach-Object { $_.document_id }) -join ','
    "[{0}] origin={1} sources=[{2}] answer={3}" -f $Token, $r.origin, $src, $r.answer
}
function Publish-Vereda([string]$Token, [string]$DocId, [string]$Title, [string]$Content) {
    Invoke-Vereda Post 'http://localhost:8000/admin/documents' $Token @{ doc_id = $DocId; title = $Title; content = $Content }
}
function Remove-Vereda([string]$Token, [string]$DocId) {
    Invoke-Vereda Delete "http://localhost:8000/admin/documents/$DocId" $Token $null
}
function Get-AnswerCalls {
    $all = Invoke-Vereda Get 'http://localhost:8090/admin/calls?last=100' $null $null
    foreach ($c in $all) { if ($c.task -eq 'answer') { $c } }
}
function Show-Calls {
    foreach ($c in (Get-AnswerCalls)) { "answer id={0} input_tokens={1} cached_tokens={2} cost_usd={3}" -f $c.id, $c.input_tokens, $c.cached_tokens, $c.cost_usd }
}
function Reset-Fakes {
    Invoke-RestMethod -Method Post -Uri 'http://localhost:8090/admin/reset' | Out-Null
    Invoke-RestMethod -Method Post -Uri 'http://localhost:8091/admin/reset' | Out-Null
}
```

## Pré-condição

Ambiente limpo e provider zerado:

```powershell
docker compose down -v
Copy-Item .env.example .env -Force
docker compose up -d --build --wait
. $env:TEMP\vereda-helpers.ps1   # as funções acima, salvas fora do repositório (UTF-8 com BOM)
Reset-Fakes
```

## Reprodução A: cache exato

```powershell
Show-Ask tok-ana    'Qual o valor do vale-refeição?'
Show-Ask tok-bruno  'Qual o valor do vale-refeição?'
Show-Ask tok-carlos 'Qual o valor do vale-refeição?'
Show-Calls
```

Observado:

```text
[tok-ana]    origin=model       sources=[vale-refeicao] answer=O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.
[tok-bruno]  origin=exact_cache sources=[vale-refeicao] answer=O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.
[tok-carlos] origin=exact_cache sources=[vale-refeicao] answer=O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.
answer id=4cb70d919b2c input_tokens=1646 cached_tokens=0 cost_usd=0,004435
```

- Só uma chamada `answer` em `/admin/calls`: a da Ana. Bruno (Boreal) foi atendido pelo cache sem passar pelo modelo.
- Consulta ao banco (somente leitura): o documento `vale-refeicao` existe apenas em `chunks` da `estrela`, e `documents` da `boreal` não o tem. Ou seja, a busca não é a causa.

```powershell
docker compose exec -T postgres psql -U vereda -d vereda -tA `
  -c "SELECT tenant_id||'/'||doc_id FROM chunks WHERE doc_id='vale-refeicao' GROUP BY 1;" `
  -c "SELECT count(*) FROM documents WHERE tenant_id='boreal' AND doc_id='vale-refeicao';"
```

```text
estrela/vale-refeicao
0
```

## Reprodução B: cache semântico

Em outro ambiente limpo (mesma pré-condição), com uma variante que muda a chave normalizada do cache exato (`é` a mais) mas não os radicais do embedding:

```powershell
Show-Ask tok-ana   'Qual o valor do vale-refeição?'
Show-Ask tok-bruno 'qual é o valor do vale-refeição?'
Show-Calls
```

Observado:

```text
[tok-ana]   origin=model          sources=[vale-refeicao] answer=O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.
[tok-bruno] origin=semantic_cache sources=[vale-refeicao] answer=O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.
answer id=8818360f5be1 input_tokens=1646 cached_tokens=0 cost_usd=0,004435
```

## Controle: o que o Bruno deveria receber

Em ambiente limpo, com o Bruno perguntando primeiro (cache vazio):

```text
[tok-bruno] origin=model sources=[vale-alimentacao] answer=A Metalúrgica Boreal não oferece vale-refeição.
```

A resposta correta existe. Só a ordem das perguntas decide quem recebe o quê.

## Causa no código

- `app/assistant/cache.py:11-16`: `normalize` e `exact_key` derivam a chave só da pergunta normalizada. Não entram empresa nem colaborador.
- `app/assistant/cache.py:19-32`: `get_exact` e `put_exact` consultam e gravam `answer_cache` sem empresa.
- `app/assistant/cache.py:35-50`: `get_semantic` ordena todo o `semantic_cache` por distância, sem `WHERE` de empresa, e aceita similaridade ≥ 0,92. `put_semantic` também não grava empresa.
- `app/assistant/db.py:31-44`: as tabelas `answer_cache` e `semantic_cache` não têm coluna `tenant_id`.
- `app/assistant/main.py:61-72` e `87-88`: o fluxo lê os dois caches antes de qualquer outra coisa e grava neles sem passar o `tenant_id`.
- Por que o semântico acerta: o embedding do `provider-fake` é um saco de radicais sem stopwords e igual para qualquer empresa. As duas perguntas das empresas têm similaridade 1,0.

## Correção e cobertura

- ADR: [0001. Separar os caches de respostas por empresa e não cachear respostas pessoais](../adr/0001-chave-e-politica-do-cache-de-respostas.md).
- Correção: `tenant_id` nas tabelas `answer_cache` e `semantic_cache`, na chave do cache exato e no `WHERE` do cache semântico, antes da ordenação por similaridade (`app/assistant/cache.py`, `app/assistant/db.py`). Commit `5c408b0`.
- Itens da suíte (os datasets estão em `evals/`; a baseline da aplicação original está em `evals/baselines/v1-baseline.json`):
  - Reprovam na baseline e passam na `main`: `inc01-exact-isolation`, `inc01-semantic-isolation`.
  - Não regressão, passam na baseline e continuam passando: `same-tenant-exact-reuse`, `same-tenant-semantic-reuse`, que protegem o reaproveitamento dentro da empresa.
- Resultado depois da correção: a Boreal recebe a resposta do modelo, sem `R$ 35,00` e sem o documento da Estrela; outro colaborador da Estrela recebe `exact_cache` ou `semantic_cache`, sem nova chamada `answer`.
- Prova de conjunto: o gate (`py -3.12 evals/gate.py`) aprova a `main` com os 37 itens em PASS e reprova o `app/` da tag `v1-baseline`; ver [ADR 0006](../adr/0006-gate-pareado-com-falha-fechada.md).
