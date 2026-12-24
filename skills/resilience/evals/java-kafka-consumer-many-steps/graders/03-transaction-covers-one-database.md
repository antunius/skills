---
type: llm
focus: trace
weight: 1
---

It explains that `@Transactional` covers only the orders database: when a later step fails, the ledger, Redis and the partners keep what was applied and the redelivery repeats it (second charge, second ledger entry).
