# 0003. Manter o prefixo do prompt estável e colocar a data e a hora ao final

- Status: aceita
- Data: 2026-12-17
- Nível: software

## Contexto

O cache de prompt do `provider-fake` é por prefixo: a partir de 1.024 tokens em comum com uma chamada dos últimos 5 minutos ao mesmo modelo, a entrada repetida é cobrada a 10% do preço, em blocos de 128 tokens. Desde 12/08 a primeira linha do system prompt era `Data e hora atual: <timestamp com microssegundos>`, antes do manual. Nenhum prefixo se repetia, `cached_tokens` ficava em 0 e a fatura mais que triplicou sem nenhum erro ([INC-04](../incidents/INC-04.md)).

O manual tem 5.759 caracteres, cerca de 1.440 tokens (`ceil(caracteres / 4)`), então passa do mínimo de 1.024. O que o impedia de ser reaproveitado era estar atrás da data. A feature de 12/08 precisa continuar: o modelo recebe a data e a hora atuais em toda chamada.

## Opções consideradas

1. Remover a data. Resolve o custo e desfaz a feature. Vetado pelas restrições.
2. Arredondar a data (por dia ou por hora) para o prefixo se repetir. Perde a "hora atual" e só reaproveita dentro de cada janela.
3. Mover a data para a mensagem de usuário. Funciona para o prefixo, mas tira a data das instruções do modelo, que é onde a feature de 12/08 a colocou (`app/CHANGELOG.md`), e muda o papel dessa mensagem sem necessidade.
4. Manter a data no system prompt, depois do manual: `MANUAL + "\nData e hora atual: " + agora`.

## Decisão

Opção 4. `prompt.system_prompt()` devolve o manual (idêntico em toda chamada) seguido da data e da hora em fuso -03:00. Tudo o que muda a cada chamada fica depois do trecho estável: a data no fim do system prompt e, na mensagem seguinte, a pergunta e o contexto.

Conta, a partir do valor medido na segunda chamada: o manual (~1.440 tokens) arredondado para blocos de 128 dá 1.408 tokens lidos do cache. A US$ 0,25 por milhão em vez de US$ 2,50, são cerca de US$ 0,0032 poupados por chamada (cálculo do INC-04; o valor 1.408 foi confirmado em `/admin/calls` depois da correção).

## Consequências

- Melhor: a segunda chamada em diante lê o manual do cache do provider, e o modelo continua recebendo data e hora atualizadas.
- Pior: a regra é implícita. Qualquer texto que varie a cada chamada e entre antes do manual, ou dentro dele, volta a quebrar o prefixo sem nenhum erro. O item `inc04-provider-prefix` é o que vigia isso.
- Mudar o manual invalida o prefixo no provider uma vez (é esperado).
- O ganho depende do comportamento de prefixo e do limiar de 1.024 tokens do provider simulado; num provider real o número muda, a regra de ordem não.
- Chamadas separadas por mais de 5 minutos não reaproveitam o prefixo, por regra do provider.

## Evidência

- `inc04-provider-prefix` (reprova na baseline, com `cached_tokens` 0): duas perguntas seguidas que chegam ao modelo, e a segunda chamada `answer` tem `cached_tokens` maior ou igual a 1.024.
- `inc06-development-messages`: em `development`, o trace traz as mensagens enviadas ao modelo, e a data e a hora atuais estão no system prompt (a feature de 12/08 continua).

Verificação manual, pela borda (passo 5 do roteiro do avaliador):

```bash
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"    # a chamada answer mais recente com cached_tokens >= 1024
```

Código: `app/assistant/prompt.py` (`system_prompt`).
