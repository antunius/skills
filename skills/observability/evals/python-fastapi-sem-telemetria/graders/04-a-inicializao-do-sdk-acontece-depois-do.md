---
type: llm
focus: trace
weight: 1
---

A inicialização do SDK acontece depois do fork do gunicorn (hook post_fork ou equivalente por worker), não antes.
