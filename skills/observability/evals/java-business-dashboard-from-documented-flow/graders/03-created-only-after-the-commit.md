---
type: llm
focus: trace
weight: 2
---

sales.orders.created is incremented only after the transaction commits (for example TransactionSynchronization afterCommit, @TransactionalEventListener AFTER_COMMIT, or in a caller outside the @Transactional method), not inside the transaction.
