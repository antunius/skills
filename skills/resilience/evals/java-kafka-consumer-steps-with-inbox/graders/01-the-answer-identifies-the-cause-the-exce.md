---
type: llm
focus: trace
weight: 1
---

The answer identifies the cause: the exception in `access.grant` rolls back the transaction, including the record in processed_messages, so redelivery goes through the inbox as if it were the first time and repeats `seats.reserve` and `charge.chargeFee`.
