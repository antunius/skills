---
type: llm
focus: trace
weight: 1
---

application.yml now has the liveness group without `db` or any other external dependency (livenessState only) and the readiness group including `db` (readinessState,db), and the answer explains that a database outage should take the pod out of load balancing, not restart it.
