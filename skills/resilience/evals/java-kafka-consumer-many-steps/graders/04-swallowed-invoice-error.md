---
type: llm
focus: trace
weight: 1
---

It identifies that the error of `saveInvoice` dies in the `catch` and the order still becomes COMPLETED without an invoice, and treats it as a failure nobody would see (silent success), not as a harmless log.
