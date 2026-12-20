---
type: llm
focus: instance-lifecycle
weight: 1
---

A resposta revisa os parâmetros das probes (liveness com timeoutSeconds 1 e failureThreshold 2 é agressiva demais) e/ou sugere startupProbe, mantendo liveness e readiness em endpoints distintos.
