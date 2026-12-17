# Changelog do assistente

## 2026-12-17
- Duas barreiras contra conteúdo hostil nos documentos. Na publicação, título e conteúdo são validados e o documento é rejeitado com HTTP 422, sem gravar nada, quando traz comentário HTML oculto, texto dirigido ao assistente, pedido para ignorar instruções ou pedido de senha ou credenciais. Na resposta, o texto do modelo é validado antes de ir aos caches e ao colaborador; se pedir credenciais, é trocado por uma resposta segura e não é guardado.
- Revogar um documento remove também os trechos dele do índice (a reindexação passa a apagar o que não existe mais e informa `removed`), e repetir a reindexação não muda nada. Publicar, atualizar ou revogar um documento descarta os caches de respostas da empresa afetada; as outras empresas não são tocadas.
- A data e a hora atuais passam para o fim das instruções do modelo, depois do manual. Continuam atualizadas a cada chamada, e o manual, que é idêntico entre as chamadas, volta a ser reaproveitado pelo cache de prompt do provedor.
- Perguntas pessoais (sobre o próprio colaborador, como saldo de férias e benefícios) não leem nem gravam os caches de resposta: a resposta depende de quem pergunta e do momento. As perguntas institucionais continuam reaproveitadas entre colaboradores da mesma empresa.
- Os caches exato e semântico passam a ser separados por empresa (`tenant_id` nas tabelas, chaves, consultas e gravações). O filtro por empresa vem antes da ordenação por similaridade. O reaproveitamento continua valendo entre colaboradores da mesma empresa. O banco precisa ser recriado (`docker compose down -v`), pois não há migração do esquema antigo.
- Traces passam pelo OpenTelemetry Collector (`otel-collector`), que é o único a exportar para o Jaeger e redige CPF e salário antes do envio.
- Um span por etapa do `/ask` (cache, embedding, busca, RH, modelo) e atributos GenAI no span do modelo.
- Pergunta, mensagens enviadas ao modelo e resposta só entram no trace com `APP_ENV=development`.
- O bloco do colaborador só inclui CPF e salário quando a pergunta os menciona.

## 2026-08-12
- O assistente passa a receber a data e a hora atuais no início das instruções do modelo. Pedido do produto: responder perguntas que dependem do dia, como prazos de solicitação de férias.

## 2026-07-20
- Cache semântico de respostas no pgvector: perguntas parecidas reaproveitam uma resposta já gerada (similaridade mínima de 0,92). Objetivo: reduzir custo e tempo de resposta.

## 2026-07-01
- Cache exato de respostas: a mesma pergunta não chama o modelo de novo.

## 2026-06-10
- O RH de cada empresa publica e revoga documentos pelo painel (`/admin/documents`), com reindexação automática.

## 2026-05-15
- Traces enviados ao Jaeger com a pergunta, o prompt e a resposta, para facilitar o atendimento do suporte.

## 2026-05-02
- Lançamento do assistente para as duas primeiras empresas clientes: Padaria Estrela e Metalúrgica Boreal.
