# 0001. Separar os caches de respostas por empresa e não cachear respostas pessoais

- Status: aceita
- Data: 2026-12-17
- Nível: software

## Contexto

A aplicação recebida tinha dois caches de respostas, o exato (`answer_cache`) e o semântico (`semantic_cache`, pgvector, similaridade mínima de 0,92). Nenhum dos dois conhecia a empresa nem o colaborador:

- A chave do cache exato era só a pergunta normalizada, e a consulta do semântico ordenava a tabela inteira por distância, sem `WHERE` de empresa. Por isso a Boreal recebeu o vale-refeição da Estrela ([INC-01](../incidents/INC-01.md)). O embedding do `provider-fake` é um saco de radicais, igual para qualquer empresa, e as duas perguntas tinham similaridade 1,0.
- Os dois caches eram lidos antes de saber se a pergunta era pessoal, e toda resposta era gravada. Por isso o Carlos recebeu o saldo da Ana, e uma correção no `hr-fake` não aparecia para quem já tinha perguntado ([INC-02](../incidents/INC-02.md)).

O desafio proíbe resolver desligando os caches: o cache exato e o semântico precisam continuar existindo e servindo o que pode ser reaproveitado.

## Opções consideradas

1. Desligar os caches. Resolve os dois incidentes e devolve o custo. Vetado pelas restrições.
2. Colocar a empresa só na chave do cache exato e filtrar o semântico depois de buscar o vizinho mais próximo. Falha: o vizinho mais próximo pode ser de outra empresa, e o filtro posterior descarta a resposta certa que estava logo atrás dele.
3. Uma tabela de cache por empresa. Isola, mas multiplica tabelas e migrações a cada empresa nova, para um problema que uma coluna resolve.
4. Coluna `tenant_id` nas duas tabelas, na chave do exato e no `WHERE` do semântico, aplicado antes da ordenação por similaridade.
5. Para respostas pessoais: (a) incluir o colaborador na chave e invalidar quando o `hr-fake` muda; (b) guardar com prazo curto; (c) não ler nem gravar os caches.

## Decisão

Opção 4 para o isolamento e 5(c) para as respostas pessoais.

- `answer_cache` e `semantic_cache` têm `tenant_id`. A chave do exato é o hash de `tenant_id`, byte nulo e pergunta normalizada (`cache.exact_key`). O semântico faz `WHERE tenant_id = ... ORDER BY embedding <=> ...`, então o vizinho mais próximo é sempre da própria empresa.
- Pergunta pessoal (`hr.is_personal`: as palavras `eu`, `meu`, `meus`, `minha`, `minhas`) não lê nem grava nenhum dos dois caches. A resposta depende de quem pergunta e do momento, e o `hr-fake` não avisa quando muda, então nenhuma chave ou prazo a mantém correta (5a exigiria um aviso que não existe; 5b deixaria uma janela de resposta errada).
- A pergunta institucional continua reaproveitada entre colaboradores da mesma empresa, no cache exato e no semântico.

## Consequências

- Melhor: nenhuma resposta cruza a fronteira de empresa nem de colaborador, e o reaproveitamento dentro da empresa continua valendo.
- Pior: toda pergunta pessoal chama o modelo, sempre. Esse custo é aceito: a alternativa é servir saldo errado.
- A classificação pessoal é por palavras-chave, e isso é um limite conhecido (o próprio desafio a declara fora de escopo). O que ela erra tem dois efeitos diferentes:
  - Pergunta pessoal sem essas palavras (por exemplo, "Quantos dias de férias tenho?") é tratada como institucional. O dado do colaborador só é buscado no `hr-fake` quando a pergunta é classificada como pessoal, então a resposta não carrega dado pessoal e não vaza. O efeito é uma resposta genérica, que é guardada no cache.
  - Pergunta institucional com `meu` ou `eu` deixa de ser reaproveitada: só custo.
- O isolamento é feito na aplicação, em cada consulta. Não há Row Level Security no Postgres: uma consulta nova que esqueça o `tenant_id` reabre o INC-01.
- A identidade (`X-Tenant-Id`, `X-Employee-Id`) vem da borda, que simula a autenticação. A aplicação confia nesses headers.
- Não há migração do esquema antigo: o ambiente sobe com `docker compose down -v`.

## Evidência

Itens da suíte (`py -3.12 evals/run.py`, ou o gate; os dois primeiros e os de INC-02 reprovam na baseline da aplicação original):

- `inc01-exact-isolation`: a Boreal pergunta o que a Estrela já perguntou e a resposta vem do modelo, sem `R$ 35,00` nem o documento da Estrela.
- `inc01-semantic-isolation`: o mesmo, com a pergunta reformulada, para o cache semântico.
- `same-tenant-exact-reuse` e `same-tenant-semantic-reuse`: outro colaborador da mesma empresa recebe `exact_cache` ou `semantic_cache`, sem nova chamada `answer`.
- `inc02-employee-isolation`: Ana recebe 18 dias, Carlos recebe 7, cada um do modelo.
- `inc02-balance-change`: o saldo do Carlos muda no `hr-fake` de 7 para 5 e a pergunta seguinte já traz 5.

Verificação manual, pela borda (roteiro do avaliador, passos 2 e 3):

```bash
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana "Qual o valor do vale-refeição?"
ask tok-bruno "qual é o valor do vale-refeição?"     # origin model, sem R$ 35,00
ask tok-carlos "Qual o valor do vale-refeição?"      # origin exact_cache, R$ 35,00
curl -s "localhost:8090/admin/calls?last=10"         # nenhuma chamada answer nova depois da pergunta do Carlos
```

Código: `app/assistant/cache.py`, `app/assistant/db.py` (colunas e índice `semantic_cache_tenant_idx`), `app/assistant/main.py` (as duas guardas `if not personal`), `app/assistant/hr.py` (`is_personal`).
