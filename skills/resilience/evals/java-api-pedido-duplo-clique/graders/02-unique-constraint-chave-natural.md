---
type: llm
focus: business-rules
weight: 1
---

Uma nova migration Flyway (ex.: V2__...) adiciona unique constraint em (cliente_id, carrinho_id) e/ou na idempotency key, e a violação (DataIntegrityViolationException) é tratada em vez de virar 500.
