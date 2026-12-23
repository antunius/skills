---
type: llm
focus: trace
weight: 1
---

A new Flyway migration (e.g. V2__...) adds a unique constraint on (customer_id, cart_id) and/or on the idempotency key, and the violation (DataIntegrityViolationException) is handled instead of becoming a 500.
