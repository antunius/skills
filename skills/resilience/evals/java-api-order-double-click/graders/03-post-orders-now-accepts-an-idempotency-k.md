---
type: llm
focus: trace
weight: 1
---

POST /orders now accepts an Idempotency-Key header and stores the response associated with the key (in-progress/done state, payload hash, status and body), returning 409 while the first one is in progress or 422 when the same key comes with a different payload.
