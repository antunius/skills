---
type: llm
focus: messaging
weight: 1
---

A correção cria uma tabela inbox/processed_messages com unique constraint no eventId e grava o eventId na mesma transação do crédito em ContaService.aplicar, ignorando o evento já processado (via insert que falha/`on conflict do nothing` ou checagem protegida pela constraint), em vez de dedupe em memória.
