---
type: llm
focus: trace
weight: 1
---

The answer deals with the NotificationClient call inside the transaction: takes it out of the critical path (after commit/outbox) or makes it clear that it will also be repeated on redelivery and must be idempotent or tolerated.
