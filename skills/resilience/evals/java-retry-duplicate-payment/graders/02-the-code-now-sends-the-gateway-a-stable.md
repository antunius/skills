---
type: llm
focus: trace
weight: 1
---

The code now sends the gateway a stable idempotency key derived from the order (e.g. an `Idempotency-Key` header with the orderId or a persisted attempt id), reused in every attempt, and/or removes the retry on ambiguous errors such as a read timeout, keeping retry only where repeating is safe.
