---
type: llm
focus: trace
weight: 1
---

The SDK initialization happens after the gunicorn fork (post_fork hook or per-worker equivalent), not before.
