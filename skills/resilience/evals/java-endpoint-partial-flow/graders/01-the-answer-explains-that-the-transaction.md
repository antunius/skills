---
type: llm
focus: trace
weight: 1
---

The answer explains that the `@Transactional` on OrderService.checkout undoes only the local database: when delivery or e-mail fails, the order disappears in the rollback, but the stock reservation and the charge already made remain (which is why there is a charge without an order).
