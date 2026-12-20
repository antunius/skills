---
type: llm
focus: instance-lifecycle
weight: 1
---

O k8s/deployment.yaml ganha um hook `preStop` (ex.: sleep de alguns segundos para o endpoint sair do Service/ingress) e `terminationGracePeriodSeconds` maior que preStop + timeout-per-shutdown-phase, no lugar dos 5s atuais.
