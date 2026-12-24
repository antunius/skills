---
type: llm
focus: trace
weight: 1
---

If any alert uses a haproxy_* metric, it is only for what the service cannot see (no backend available, refused connection), it filters the orders backend and it is identified as a proxy signal. Not using HAProxy at all also passes.
