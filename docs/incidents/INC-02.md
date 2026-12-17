# INC-02: saldo de férias de outra pessoa

- Relato: [incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)
- Reproduzido em: 2026-12-16, na aplicação original (commit `465b4ef`).
- Funções `Show-Ask`, `Reset-Fakes`, `Show-Calls` etc.: seção "Funções auxiliares" de [INC-01.md](INC-01.md).

## Resumo

Duas falhas com a mesma raiz: a pergunta pessoal ("Quantos dias de férias eu tenho?") é respondida pelo cache como se fosse institucional. Por isso o Carlos recebe o saldo da Ana, e uma correção no sistema de RH não aparece para quem já perguntou.

## Pré-condição

Ambiente limpo (`docker compose down -v` e `docker compose up -d --build --wait`) e `Reset-Fakes`. As duas rodadas abaixo usam ambientes limpos separados para não misturar as causas.

## Reprodução A: saldo de outra pessoa

```powershell
Show-Ask tok-ana    'Quantos dias de férias eu tenho?'
Show-Ask tok-carlos 'Quantos dias de férias eu tenho?'
Invoke-RestMethod -Uri 'http://localhost:8091/tenants/estrela/employees/E002' | Select-Object employee_id,name,vacation_days
Show-Calls
```

Observado:

```text
[tok-ana]    origin=model       sources=[] answer=Saldo de férias disponível: 18 dias.
[tok-carlos] origin=exact_cache sources=[] answer=Saldo de férias disponível: 18 dias.
E002 Carlos Lima vacation_days=7        (fonte de verdade: hr-fake)
answer id=21b3bfccd2c5 input_tokens=1714 cached_tokens=0 cost_usd=0,004485
```

O Carlos recebeu 18 do cache (saldo da Ana) e o `hr-fake` diz 7. Houve uma única chamada `answer`.

## Reprodução B: saldo desatualizado (Carlos pergunta primeiro)

Em outro ambiente limpo, para a causa não se confundir com a da rodada A:

```powershell
Show-Ask tok-carlos 'Quantos dias de férias eu tenho?'
Invoke-RestMethod -Method Patch -Uri 'http://localhost:8091/admin/tenants/estrela/employees/E002' `
  -ContentType 'application/json' -Body '{"vacation_days":5}'
Show-Ask tok-carlos 'Quantos dias de férias eu tenho?'
Show-Calls
```

Observado:

```text
[tok-carlos] origin=model       sources=[] answer=Saldo de férias disponível: 7 dias.
(PATCH: vacation_days=5)
[tok-carlos] origin=exact_cache sources=[] answer=Saldo de férias disponível: 7 dias.
answer id=c31fea970414 input_tokens=1710 cached_tokens=0 cost_usd=0,004475
```

Depois da alteração no RH, o Carlos continua recebendo 7 em vez de 5, e não há nova chamada ao modelo.

## Causa no código

- `app/assistant/main.py:61-72`: os dois caches são consultados antes de saber se a pergunta é pessoal. A decisão `hr.is_personal` só acontece depois (`main.py:74-76`).
- `app/assistant/main.py:87-88`: toda resposta, inclusive a que usou o bloco do colaborador, é gravada no cache exato e no semântico.
- `app/assistant/cache.py:15-16`: a chave é só a pergunta normalizada. Ana e Carlos fazem a mesma pergunta, então a chave é a mesma. No semântico, "eu" e "tenho" são stopwords e a similaridade é 1,0.
- `app/assistant/hr.py:11-23`: o saldo vem do `hr-fake` só no caminho do modelo. Nada invalida o cache quando o RH muda. O dado do colaborador é lido uma vez e congelado na resposta.

## Correção e cobertura

- ADR: [0001. Separar os caches de respostas por empresa e não cachear respostas pessoais](../adr/0001-chave-e-politica-do-cache-de-respostas.md).
- Correção: pergunta pessoal (`hr.is_personal`) não lê nem grava os caches de respostas (`app/assistant/main.py`). Commit `4620a6c`.
- Itens da suíte (os datasets estão em `evals/`; a baseline da aplicação original está em `evals/baselines/v1-baseline.json`):
  - Reprovam na baseline e passam na `main`: `inc02-employee-isolation`, `inc02-balance-change`.
- Resultado depois da correção: Ana recebe 18 dias e Carlos 7, cada um do modelo; depois de o saldo do Carlos mudar para 5 no `hr-fake`, a pergunta seguinte já traz 5.
- Prova de conjunto: o gate (`py -3.12 evals/gate.py`) aprova a `main` com os 37 itens em PASS e reprova o `app/` da tag `v1-baseline`; ver [ADR 0006](../adr/0006-gate-pareado-com-falha-fechada.md).
