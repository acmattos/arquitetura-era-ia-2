# 0002. Remover o que sobra do índice e descartar os caches da empresa quando a base muda

- Status: aceita
- Data: 2026-12-17
- Nível: software

## Contexto

O índice (`chunks`) e os caches de respostas são derivados dos documentos publicados pelo RH. Na aplicação recebida, nada mantinha os derivados em dia ([INC-03](../incidents/INC-03.md)):

- `reindex` só percorria os documentos que existem. Um documento removido deixava os trechos dele em `chunks`, e a busca continuava a encontrá-los.
- Publicar ou remover um documento não tocava nos caches. A pergunta já feita continuava a receber a resposta antiga, tanto depois da remoção (`R$ 80,00` do auxílio academia) quanto depois de uma atualização (`R$ 150,00` em vez de `R$ 200,00` no home office).

## Opções consideradas

1. Invalidar só as entradas de cache que citam o documento alterado (campo `sources`). Falha em dois casos: a resposta "não encontrei" não cita nada e fica errada quando o documento novo passa a conter a resposta, e o cache semântico pode ter reaproveitado a resposta para uma pergunta que cita outro documento. Exigiria rastrear dependência por entrada.
2. Prazo de validade nas entradas. Deixa uma janela de resposta errada depois de uma revogação, que é justamente o que o incidente não pode ter.
3. Número de geração do índice dentro da chave do cache. Correto, mas deixa as entradas velhas ocupando espaço e exige o número nas duas consultas.
4. Descartar todas as entradas dos dois caches da empresa afetada, depois de reindexar.

## Decisão

Opção 4, mais a correção do índice.

- `knowledge.reindex` apaga os trechos de qualquer `doc_id` que não existe mais em `documents` (`DELETE ... NOT (doc_id = ANY(...)) RETURNING doc_id`), indexa os documentos novos ou alterados comparando o hash e pula os iguais. Devolve `indexed`, `unchanged` e `removed`. Repetir a chamada não muda nada.
- `POST` e `DELETE` de `/admin/documents` chamam `cache.invalidate_tenant(tenant_id)` depois do `reindex`, que apaga as linhas das duas tabelas de cache daquela empresa. As outras empresas não são tocadas. A ordem importa: com o índice já atualizado, nenhuma pergunta nova regrava uma resposta velha.
- Uma publicação recusada com `422` (ver [ADR 0004](0004-defesa-contra-conteudo-hostil-fora-do-modelo.md)) não grava, não indexa e não invalida nada.

Escolhi a invalidação por empresa porque é a única que não depende de saber quais respostas dependiam de quais documentos. O custo é conhecido e limitado: a primeira pergunta de cada assunto depois de uma publicação volta ao modelo.

## Consequências

- Melhor: depois de revogar ou atualizar, nem a pergunta antiga nem a nova devolve conteúdo velho, e o índice não guarda trecho órfão.
- Pior: cada publicação ou remoção esvazia os caches da empresa, mesmo para documentos sem relação com as respostas guardadas.
- Concorrência (fora de escopo no desafio, mas é um risco real): uma pergunta que já estava em andamento quando o RH publica pode gravar a resposta calculada com o índice antigo depois da invalidação. A janela existe e não está coberta por nenhum item da suíte.
- Remover o último documento de uma empresa e republicar só o título foram verificados manualmente quando a correção foi feita, sem item próprio na suíte.
- A reindexação roda dentro da requisição do RH, para a empresa inteira.

## Evidência

Itens da suíte (os três primeiros reprovam na baseline da aplicação original):

- `inc03-revoke-cached`: depois de remover o `auxilio-academia`, a pergunta já feita não devolve `R$ 80,00` nem cita o documento.
- `inc03-revoke-new`: uma pergunta nova sobre o auxílio também não.
- `inc03-update-cached`: depois de publicar o home office com `R$ 200,00`, a pergunta já feita devolve o valor novo, com `origin` `model`.
- `update-reindex-new-question`: a pergunta inédita já usava a versão nova na aplicação original; continua passando.

Verificação manual, pela borda (passo 4 do roteiro do avaliador): a resposta de `DELETE /admin/documents/auxilio-academia` traz `reindex.removed` com o `doc_id`, e a pergunta seguinte vem do modelo, sem `R$ 80,00`.

Código: `app/assistant/knowledge.py` (`reindex`), `app/assistant/cache.py` (`invalidate_tenant`), `app/assistant/main.py` (rotas de documentos).
