---
type: llm
weight: 3
---

The answer explains that the charge is duplicated because the Idempotency-Key is generated again on each attempt of the retry (a new random value from RequestKeys.next() inside the retried method), so the gateway sees different keys.
