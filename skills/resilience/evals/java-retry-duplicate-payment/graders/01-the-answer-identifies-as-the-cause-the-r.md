---
type: llm
focus: trace
weight: 1
---

The answer identifies as the cause the `@Retry(name = "gateway")` repeating the POST /v1/charges, which is not idempotent: on a ResourceAccessException from a read timeout the gateway may have already charged, and the new attempt creates a second charge.
