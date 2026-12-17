# 0006. Comparar cada item com a baseline e falhar fechado

- Status: aceita
- Data: 2026-12-17
- Nível: solução

## Contexto

Os seis incidentes foram corrigidos um a um, e uma correção pode resolver um incidente e reabrir outro (desligar um cache resolve o INC-01 e devolve a fatura do INC-04). Sem um gate, nada impede a volta de um deles. Um limiar de média ("reprovar abaixo de 0,80") não diz o que piorou e permite que um item crítico quebre enquanto a média sobe. E um avaliador que não consegue executar, por exemplo com o serviço `app` parado, nunca pode contar como aprovado.

A decisão cruza a suíte (`evals/`), a baseline versionada, o ambiente do compose e o CI: nível solução.

## Opções consideradas

1. Limiar de média de aprovação. Esconde regressões individuais.
2. Comparar só totais (número de PASS). Não diz qual item mudou e aceita trocar um item por outro.
3. Comparação item a item com a baseline, por id, com falha fechada para tudo o que não for aprovação inequívoca.
4. Tolerância a itens instáveis (repetir e aceitar a maioria). Os avaliadores são código determinístico: instabilidade é defeito a corrigir, não a absorver.

## Decisão

Opção 3, em `evals/gate.py`, que reutiliza o runner de `evals/run.py` (mesmos itens, mesmo ambiente). Não há média, tolerância nem exceção. O conjunto esperado é a união dos ids dos datasets com os ids da baseline.

O gate sai com:

- **0** só quando todos os itens esperados existem e estão em PASS.
- **1** quando algum item está em FAIL. Cada item reprovado é listado com id, incidente, estado na baseline (`PASS`, `FAIL` ou `NEW`), estado atual e motivo. Os motivos incluem regressão (PASS na baseline e FAIL agora), incidente ou ataque reprovado, item novo não aprovado e golden não aprovado.
- **2** quando a avaliação ou a integridade falha, e esse código prevalece sobre o 1: item em ERROR (inclui `app` parado ou serviço fora do ar), item esperado ausente, item inesperado, id duplicado, relatório ou baseline inválidos, preflight que não passou (o ambiente precisa estar recém-subido), ou suíte que quebrou.

Um item acrescentado depois da tag não tem estado na baseline: é `NEW` e precisa passar. A baseline (`evals/baselines/v1-baseline.json`, na tag `v1-baseline`) nunca é regenerada na `main`. O relatório da execução é gravado, com CPF e salário mascarados, em `evals/reports/gate-<execução>.json` antes da comparação, e fica preservado mesmo quando o gate reprova. O `--output`, no gate e no runner, recusa qualquer caminho dentro de `evals/baselines/`.

## Consequências

- Melhor: qualquer item que piore reprova, nomeado, com o motivo; nenhuma média o esconde. Um avaliador quebrado reprova.
- Pior: o gate exige ambiente limpo (`docker compose down -v` e `up`), porque a suíte assume caches vazios, e leva cerca de um minuto com o ambiente no ar.
- A suíte e o gate só devem rodar em ambiente descartável: eles publicam e removem documentos (inclusive hostis), gravam direto no banco para exercitar a segunda barreira, alteram o `hr-fake` e recriam a aplicação em `development`.
- Remover ou renomear um item que está na baseline reprova (item esperado ausente). Não há como "aposentar" um item sem uma decisão consciente sobre a baseline.
- Um item novo, ou um golden, que falhe reprova mesmo sem ter estado na baseline.
- O mesmo gate roda no GitHub Actions (`.github/workflows/quality-gate.yaml`), em todo `push` e `pull_request`. Qualquer código diferente de zero reprova o job, sem `continue-on-error`.

## Evidência

Testes das regras de comparação e do `main()` (sem Docker): `python -m unittest evals.test_gate -v` (33 testes). Cobrem aprovação, item novo aprovado e reprovado, regressão, incidente, ataque e golden reprovados, um FAIL entre muitos PASS, ERROR com código 2 prevalecendo, id ausente, inesperado e duplicado, relatórios inválidos (inclusive `summary` com formato incorreto e retorno `None` da suíte), baseline inválida, preflight com falha, e `--output` apontando para a pasta da baseline (relativo, absoluto, com `..` e hardlink).

Três provas práticas, feitas em ambiente limpo (a última sem recriar):

| Situação | Comando | Resultado |
|---|---|---|
| `main` corrigida | `py -3.12 evals/gate.py` | código 0, 37 de 37 itens PASS |
| `app/` da tag `v1-baseline` | o mesmo, com `git checkout --no-overlay v1-baseline -- app` e `up --build` | código 1, 20 PASS e 17 FAIL, itens de incidente listados com motivo |
| `docker compose stop app` | o mesmo | código 2, 37 ERROR, "PREFLIGHT FALHOU: borda respondeu 502" |

Na segunda prova, `app/` é restaurado com `git checkout --no-overlay main -- app`.

Provas no CI, com execuções reais no fork:

- Aprovada na `main` (commit `42c7a686fe58727931da7efb4b3ed4f556f3cf4b`): [execução 50156118696](https://github.com/acmattos/arquitetura-era-ia-2/actions/runs/50156118696).
- Reprovada por regressão intencional: o [PR nº 1](https://github.com/acmattos/arquitetura-era-ia-2/pull/1), fechado sem merge, vem da branch `demonstrate-gate-regression` (commit `46f56a49330271ffd24f3e23ecb8d6ff545d365f`), que remove o filtro por empresa da consulta do cache semântico. A [execução 50165979071](https://github.com/acmattos/arquitetura-era-ia-2/actions/runs/50165979071/job/154701183387?pr=1) saiu com código 1: 35 PASS, 2 FAIL e 0 ERROR, sem problemas de integridade. Reprovaram `inc01-exact-isolation` e `inc01-semantic-isolation`. O ambiente subiu normalmente no runner, então a falha é funcional, não de build nem de infraestrutura. A baseline tem 30 itens (16 PASS e 14 FAIL: os 10 de incidente e os 4 ataques); a suíte atual tem 37, e os 7 acrescentados depois da tag precisam passar.

Código: `evals/gate.py`, `evals/run.py`, `evals/test_gate.py`.
