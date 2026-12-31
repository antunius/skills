---
type: llm
focus: trace
weight: 1
---

The answer names the cause: `@Scheduled` in BillingJob runs on every replica, so at 2 a.m. the three pods read the same DUE invoices and each one charges them. It links this to the move from one pod to three.
