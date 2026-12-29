---
type: llm
focus: trace
weight: 1
---

The charge sent to the gateway carries an idempotency key that is the same on every attempt and every instance for the same invoice (derived from the invoice id, for example), not a random key per call. If the gateway may not support it, the answer says so.
