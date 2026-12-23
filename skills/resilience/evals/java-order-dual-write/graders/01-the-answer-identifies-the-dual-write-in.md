---
type: llm
focus: trace
weight: 1
---

The answer identifies the dual write in OrderService.create: `kafkaTemplate.send` does not take part in the database transaction, so the event may be lost (broker down, commit later) or go out for an order whose transaction was rolled back (e.g. failure in `historyRepository.save` after the send).
