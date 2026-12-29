---
type: llm
focus: trace
weight: 1
---

There is a test or scenario with two application contexts sharing one Postgres, or two running instances of the app, that checks that the gateway received one call per invoice. Two threads on the same bean do not count.
