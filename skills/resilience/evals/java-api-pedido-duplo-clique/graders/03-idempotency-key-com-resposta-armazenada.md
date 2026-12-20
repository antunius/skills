---
type: llm
focus: business-rules
weight: 1
---

O POST /pedidos passa a aceitar header Idempotency-Key e armazena a resposta associada à chave (estado em andamento/concluído, hash do payload, status e corpo), devolvendo 409 enquanto a primeira está em andamento ou 422 quando a mesma chave vem com payload diferente.
