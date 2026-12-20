---
type: llm
focus: consistency
weight: 1
---

A resposta menciona que o consumidor do estoque precisa ser idempotente (dedupe por id do evento/pedidoId) porque a outbox entrega pelo menos uma vez.
