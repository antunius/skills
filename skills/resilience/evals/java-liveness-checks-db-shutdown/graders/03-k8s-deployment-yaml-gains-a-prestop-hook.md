---
type: llm
focus: trace
weight: 1
---

k8s/deployment.yaml gains a `preStop` hook (e.g. a sleep of a few seconds for the endpoint to leave the Service/ingress) and a `terminationGracePeriodSeconds` greater than preStop + timeout-per-shutdown-phase, in place of the current 5s.
