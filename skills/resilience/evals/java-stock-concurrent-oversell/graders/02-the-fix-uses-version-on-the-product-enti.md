---
type: llm
focus: trace
weight: 1
---

The fix uses `@Version` on the Product entity with conflict handling (limited retry or 409 to the client on ObjectOptimisticLockingFailureException) OR an atomic conditional update (`update ... set quantity = quantity - :qty where id = :id and quantity >= :qty`) that checks the number of affected rows and throws InsufficientStockException when it is 0.
