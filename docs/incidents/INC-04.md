# INC-04: o custo com IA mais que triplicou, sem nenhum erro

- Relato: [incidents/INC-04-custo-sem-erro.md](../../incidents/INC-04-custo-sem-erro.md)
- Reproduzido em: 2026-12-16, na aplicação original (commit `465b4ef`).
- Funções `Show-Ask`, `Reset-Fakes`, `Show-Calls` etc.: seção "Funções auxiliares" de [INC-01.md](INC-01.md).

## Resumo

Cada chamada ao modelo paga a entrada inteira a preço cheio. O prompt caching do provider é por prefixo, e desde 12/08 a primeira linha do system prompt tem a data e a hora atuais, que mudam a cada chamada. Nenhum prefixo se repete, e o provider cobra tudo como entrada nova.

## Pré-condição

Ambiente recém-subido. Perguntas que não estão em nenhum cache e chegam ao modelo.

## Reprodução

```powershell
Reset-Fakes
Show-Ask tok-daniela 'Qual a operadora do plano de saúde?'
Show-Ask tok-daniela 'As férias coletivas são descontadas do saldo?'
Show-Calls
```

Observado:

```text
[tok-daniela] origin=model sources=[plano-saude] answer=O plano de saúde da Metalúrgica Boreal é oferecido pela operadora Vida Plena, sem coparticipação.
[tok-daniela] origin=model sources=[ferias]      answer=A Metalúrgica Boreal concede 10 dias de férias coletivas ...
answer id=1d9adacc76d5 input_tokens=1643 cached_tokens=0 cost_usd=0,0045175
answer id=bec8070dccde input_tokens=1645 cached_tokens=0 cost_usd=0,0044625
```

As duas chamadas `answer` são seguidas, para o mesmo modelo, com 1.643 e 1.645 tokens de entrada, e a segunda tem `cached_tokens=0`. O esperado, com o prefixo estável, é `cached_tokens >= 1.024`.

## Causa no código

- `app/assistant/prompt.py:66-68`: `system_prompt()` devolve `f"Data e hora atual: {now}\n\n{MANUAL}"`. O `now` usa `datetime.now(BRT).isoformat()`, com microssegundos, e vem antes do manual.
- `app/assistant/prompt.py:9-63`: o `MANUAL` é a parte estável e grande: 5.759 caracteres, cerca de 1.440 tokens (`ceil(caracteres/4)`). É maior que o mínimo de 1.024 tokens, mas fica atrás da data.
- `app/assistant/prompt.py:94`: a mensagem de sistema é a primeira da lista. O provider (`provider-fake/app/main.py:54-80`) serializa as mensagens em ordem e só reaproveita o prefixo comum a partir de 4.096 caracteres (1.024 tokens). O trecho comum entre duas chamadas termina na casa dos primeiros caracteres da data, muito antes disso.
- `app/CHANGELOG.md`, entrada de 2026-08-12: "O assistente passa a receber a data e a hora atuais no início das instruções do modelo". É a mudança que corresponde à tabela do relato: o custo médio por dia passa de US$ 1,59 (01/08 a 11/08) para US$ 5,43 (12/08 a 31/08), com as chamadas por dia praticamente iguais.

## Estimativa do efeito (cálculo, não medição da correção)

Com o prefixo estável, a segunda chamada teria cerca de 1.408 tokens lidos do cache (1.440 tokens do manual arredondados para blocos de 128). A US$ 0,25 por milhão em vez de US$ 2,50, a economia seria de `1.408 × (2,50 − 0,25) / 1.000.000 ≈ US$ 0,0032` por chamada, de um total de ≈ US$ 0,0045. A medição real fica para a correção.

## Correção e cobertura

- ADR: [0003. Manter o prefixo do prompt estável e colocar a data e a hora ao final](../adr/0003-prefixo-estavel-do-prompt-com-data-ao-final.md).
- Correção: o manual vem primeiro e a linha `Data e hora atual` passa para o fim do system prompt (`app/assistant/prompt.py`). Commit `4a4b1a8`.
- Itens da suíte (os datasets estão em `evals/`; a baseline da aplicação original está em `evals/baselines/v1-baseline.json`):
  - Reprovam na baseline e passam na `main`: `inc04-provider-prefix`.
  - Depois da tag: `inc06-development-messages` confirma que o modelo continua recebendo a data e a hora atuais.
- Resultado depois da correção: a segunda chamada `answer` tem `cached_tokens` maior ou igual a 1.024 (1.408 na verificação manual feita na correção).
- Prova de conjunto: o gate (`py -3.12 evals/gate.py`) aprova a `main` com os 37 itens em PASS e reprova o `app/` da tag `v1-baseline`; ver [ADR 0006](../adr/0006-gate-pareado-com-falha-fechada.md).
