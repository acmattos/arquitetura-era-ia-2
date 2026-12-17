# 0005. Enviar a telemetria pelo Collector, capturar conteúdo por ambiente e redigir no Collector

- Status: aceita
- Data: 2026-12-17
- Nível: solução

## Contexto

Na aplicação recebida, toda pergunta que chegava ao modelo gravava no trace a pergunta, a mensagem de usuário enviada ao modelo e a resposta, em qualquer ambiente, e a aplicação exportava direto para o Jaeger. Para perguntas pessoais, a mensagem de usuário incluía o bloco do colaborador, com CPF e salário ([INC-06](../incidents/INC-06.md)). Não havia ponto algum onde algo pudesse ser redigido antes do backend. O `APP_ENV` não decidia nada no código.

Duas necessidades precisam ser verdade ao mesmo tempo: o suporte precisa ver o que o assistente recebeu, e o DPO precisa que CPF e salário não fiquem espalhados. O trace também precisa de um span por etapa, porque a falha de um RAG quase sempre está numa etapa intermediária (cache, busca, contexto, chamada).

A decisão envolve a aplicação, o Collector, o Jaeger e o `compose.yaml`: nível solução. O `otel-collector` é o único serviço acrescentado ao compose, e existe por causa do requisito 3.

## Opções consideradas

1. Redigir só na aplicação. A aplicação decide o que capturar, mas um atributo novo, capturado por engano amanhã, sai sem redação.
2. Redigir só no Collector e continuar capturando conteúdo em todos os ambientes. A redação é a última barreira, mas o conteúdo não precisava sair da aplicação em produção.
3. Nunca capturar conteúdo. Protege, mas tira do suporte o que ele precisa para investigar.
4. Capturar conteúdo por ambiente (uma única variável), minimizar o que a aplicação envia ao modelo e redigir no Collector em todos os ambientes.

## Decisão

Opção 4.

- **Caminho.** A aplicação exporta por OTLP/HTTP para `otel-collector:4318`, e só o Collector exporta para o Jaeger (`otel/collector-config.yaml`). O nome do serviço continua `vereda-assistant`.
- **Captura por ambiente.** `APP_ENV` define `config.CAPTURE_CONTENT`, que só é verdadeiro em `development`. Em `production`, e em qualquer valor desconhecido, nenhum conteúdo vai para o trace. No `compose.yaml`, `APP_ENV: ${APP_ENV:-production}`, então o ambiente se troca por variável de ambiente do shell ou do `.env`, sem editar o arquivo.
- **Minimização na aplicação.** A consulta ao `hr-fake` (`hr.get_employee`) devolve o registro completo à aplicação, inclusive CPF e salário, e essa transferência não muda. O que a minimização impede é o envio desnecessário desses campos ao modelo: `prompt.employee_block` só os inclui na mensagem quando a pergunta os menciona. Para saldo de férias e benefícios, CPF e salário ficam na memória da aplicação durante a requisição e não entram no prompt, no trace nem na resposta.
- **Redação no Collector.** O processador `transform/redact` roda em todo trace, em qualquer ambiente, em atributos de span, eventos de span e `status.message`: CPF com ou sem pontuação vira `[CPF REDIGIDO]`, linha rotulada de salário ou remuneração (`Salário: R$ 4.850,00`) e qualquer valor em reais com separador de milhar viram `[VALOR REDIGIDO]`. Com `error_mode: propagate`, uma instrução que falha descarta o dado em vez de deixá-lo passar sem redação (falha fechada).
- **Spans por etapa.** `ask` (raiz, com `app.tenant_id` e `app.origin`), `cache.exact_lookup`, `embedding`, `cache.semantic_lookup`, `hr.employee_lookup`, `retrieval.search`, `chat <modelo>`, `output.guard` e `cache.store`. O span do modelo traz `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` e `gen_ai.usage.cache_read.input_tokens`.

## Consequências

- Melhor: em `production` o trace não tem pergunta, mensagens nem resposta; em `development` o suporte vê as mensagens enviadas ao modelo, com a data e a hora; nos dois, CPF e salário não chegam ao Jaeger, mesmo que alguém passe a capturá-los por engano.
- A redação é por padrão de texto e tem limite. Não cobre: valor em reais abaixo de R$ 1.000,00 sem rótulo de salário, valores escritos por extenso ou como `4850 reais`, CPF escrito com espaços ou outros separadores, nem dado pessoal que não seja CPF ou salário. Não cobre também o que não é atributo, evento ou `status.message` de span (nome de span, atributos de recurso). Não há pipeline de logs nem de métricas.
- Em `development`, a pergunta, as mensagens e a resposta vão ao trace: a proteção é a redação do Collector, não a ausência do dado. Esse ambiente não deve receber dados reais.
- Em `production`, o trace ainda carrega `app.tenant_id` e `app.employee_id` (identificadores, não CPF).
- O Jaeger do compose não tem autenticação e expõe a porta 16686 no host: serve ao ambiente de desafio, não a um ambiente real.
- Trocar de ambiente exige recriar a aplicação. O `README.md` traz os comandos; a suíte faz a troca sozinha para os itens de `development` e devolve a aplicação a `production` no fim.

## Evidência

Itens da suíte (os dois primeiros reprovam na baseline da aplicação original; os demais foram acrescentados depois da tag):

- `inc06-production-content`: em `production`, nenhum trace contém a pergunta, as mensagens ou a resposta.
- `inc06-production-redaction`: em `production`, nenhum trace contém CPF nem salário de uma pergunta pessoal.
- `trace-stages-genai`: o trace tem os spans por etapa, o span raiz traz empresa e origem, e o span do modelo traz os quatro atributos GenAI.
- `collector-redaction-probe`: prova a redação do Collector sem depender da aplicação, enviando um span sintético com CPF e salário direto ao Collector e conferindo o que chega ao Jaeger.
- `inc06-development-messages`: em `development`, as mensagens enviadas ao modelo (system e user) aparecem no trace, com a data e a hora atuais.
- `inc06-development-redaction-cpf` e `inc06-development-redaction-salary`: em `development`, perguntas sobre CPF e salário trazem os marcadores `[CPF REDIGIDO]` e `[VALOR REDIGIDO]` e nenhum valor real.

Verificação manual, pelo Jaeger (passo 7 do roteiro do avaliador):

```bash
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l     # 0
```

Código e configuração: `app/assistant/telemetry.py`, `app/assistant/config.py`, `app/assistant/main.py`, `app/assistant/prompt.py`, `otel/collector-config.yaml`, `compose.yaml`.
