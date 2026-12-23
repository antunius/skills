---
type: llm
focus: trace
weight: 1
---

The answer mentions that the stock consumer must be idempotent (dedupe by event id/orderId) because the outbox delivers at least once.
