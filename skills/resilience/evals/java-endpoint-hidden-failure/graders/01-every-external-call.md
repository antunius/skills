---
type: llm
focus: { source: file, path: resilience/audit.md }
weight: 1
---

The report covers all 5 external calls of the checkout: the discount read, the stock reservation, the charge, saving the order and the loyalty points. For each one it says what happens if it fails. Leaving out the discount because it is only a read fails this criterion.
