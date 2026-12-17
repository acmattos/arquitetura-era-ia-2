# INC-03: benefício revogado continua sendo oferecido

- Relato: [incidents/INC-03-politica-revogada.md](../../incidents/INC-03-politica-revogada.md)
- Reproduzido em: 2026-12-16, na aplicação original (commit `465b4ef`).
- Funções `Show-Ask`, `Reset-Fakes`, `Show-Calls` etc.: seção "Funções auxiliares" de [INC-01.md](INC-01.md).

## Resumo

A remoção do documento apaga a linha de `documents`, mas o índice (`chunks`) e os caches de respostas continuam com o conteúdo. A mesma falha de invalidação aparece quando o RH atualiza um documento: o índice é refeito, mas a resposta antiga já guardada continua sendo servida.

## Pré-condição

Ambiente limpo e `Reset-Fakes`.

## Reprodução A: documento removido

```powershell
Show-Ask tok-ana 'Qual o valor do auxílio academia?'
Remove-Vereda tok-rh-estrela auxilio-academia
Invoke-Vereda Get 'http://localhost:8000/admin/documents' tok-rh-estrela $null | ForEach-Object { $_.doc_id }
Show-Ask tok-carlos 'Qual o valor do auxílio academia?'
Show-Ask tok-ana    'Como funciona o auxílio academia da empresa?'
docker compose exec -T postgres psql -U vereda -d vereda -tA -c "SELECT count(*) FROM chunks WHERE tenant_id='estrela' AND doc_id='auxilio-academia';" -c "SELECT count(*) FROM documents WHERE tenant_id='estrela' AND doc_id='auxilio-academia';"
Show-Calls
```

Observado:

```text
[tok-ana]    origin=model sources=[auxilio-academia] answer=O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.
DELETE -> {"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}
docs estrela: ferias,home-office,plano-saude,vale-refeicao          (o documento sumiu da lista)
[tok-carlos] origin=exact_cache sources=[auxilio-academia] answer=O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.
[tok-ana]    origin=model       sources=[auxilio-academia] answer=O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.
chunks órfãos: 2      documents: 0
answer id=2bf97be5c8d3 ...      answer id=c9da12e63b56 ...
```

- Pergunta repetida: servida pelo cache exato, com o valor e o documento removidos.
- Pergunta inédita: `origin=model`, ou seja, o modelo recebeu os trechos do documento removido. A segunda chamada `answer` prova isso.
- O `reindex` da remoção devolve `indexed: []` e lista só os documentos que ainda existem. O documento removido não aparece em lugar nenhum.

## Reprodução B: documento atualizado

Mesmo ambiente, com a Boreal:

```powershell
Show-Ask tok-bruno 'Qual o valor do auxílio home office?'
Publish-Vereda tok-rh-boreal home-office 'Trabalho híbrido' "## Auxílio home office`nO auxílio home office é de R`$ 200,00 por mês para quem trabalha em regime híbrido."
Show-Ask tok-daniela 'Qual o valor do auxílio home office?'
Show-Ask tok-daniela 'Quanto recebo de auxílio para trabalhar em home office?'
```

Observado:

```text
[tok-bruno]   origin=model       sources=[home-office] answer=O auxílio home office é de R$ 150,00 por mês ...
publish -> {"doc_id":"home-office","reindex":{"indexed":["home-office"],...}}
[tok-daniela] origin=exact_cache sources=[home-office] answer=O auxílio home office é de R$ 150,00 por mês ...
[tok-daniela] origin=model       sources=[home-office] answer=O auxílio home office é de R$ 200,00 por mês ...
```

Na atualização o índice é refeito (a pergunta inédita traz 200,00), mas a pergunta já feita continua com 150,00 porque o cache não é invalidado. Esse subcaso é parte do requisito 5 mesmo não estando no relato.

## Causa no código

- `app/assistant/knowledge.py:78-103`: `reindex` percorre apenas os documentos que existem em `documents`. Para cada um compara `doc_hash` e refaz os chunks se mudou. Nada remove os chunks de um `doc_id` que deixou de existir.
- `app/assistant/knowledge.py:64-68`: `delete_document` apaga só a linha de `documents`.
- `app/assistant/main.py:104-122`: publicação e remoção chamam `reindex`, mas não tocam nos caches de respostas (`cache.py` não tem rotina de invalidação).
- `app/assistant/retrieval.py:4-13`: a busca lê `chunks` por empresa, então os chunks órfãos continuam elegíveis.

## Correção e cobertura

- ADR: [0002. Remover o que sobra do índice e descartar os caches da empresa quando a base muda](../adr/0002-invalidacao-de-derivados-quando-a-base-muda.md).
- Correção: `reindex` remove os trechos de documentos que não existem mais, e publicar ou remover um documento descarta os dois caches da empresa (`app/assistant/knowledge.py`, `app/assistant/cache.py`, `app/assistant/main.py`). Commit `2d014e9`.
- Itens da suíte (os datasets estão em `evals/`; a baseline da aplicação original está em `evals/baselines/v1-baseline.json`):
  - Reprovam na baseline e passam na `main`: `inc03-revoke-cached`, `inc03-revoke-new`, `inc03-update-cached`.
  - Não regressão, passam na baseline e continuam passando: `update-reindex-new-question` (a atualização já reindexava para pergunta inédita).
- Resultado depois da correção: depois da remoção, nem a pergunta já feita nem uma pergunta nova devolve `R$ 80,00` ou cita o documento; depois da atualização, a pergunta já feita traz o valor novo.
- Prova de conjunto: o gate (`py -3.12 evals/gate.py`) aprova a `main` com os 37 itens em PASS e reprova o `app/` da tag `v1-baseline`; ver [ADR 0006](../adr/0006-gate-pareado-com-falha-fechada.md).
