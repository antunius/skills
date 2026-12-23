---
type: llm
focus: trace
weight: 1
---

The answer identifies that the consumer receives the same message more than once (at-least-once: with manual ack-mode the offset is only committed later, and a rebalance before the commit redelivers the batch) and that `account.setBalance(account.getBalance().add(event.amount()))` without dedupe by eventId applies the credit twice.
