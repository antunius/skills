# Business rules under failure

The technical failure only matters for what it does to the business. A retry, a double click, a Kafka redelivery or two simultaneous requests return 200 and leave the wrong state: customer charged twice, negative stock, balance that does not match the entries. None of this shows up in the error rate. That is why every scenario in this file **declares invariants** (`invariants:` in the scenario, `experiments.md` §2) and the hypothesis is only confirmed if they hold after the load and the undo.

How to write a good invariant:

| Rule | Example |
|---|---|
| Counts the state, not the response | `select count(*) from charge where order_id = 'p-1'` = 1, not "all responses 201" |
| Uses a fixed key from the load | the scenario's `body` uses `orderId: p-1` so it can be queried afterwards |
| Checks conservation, not only a limit | `stock + reservations = initial stock` catches a lost update that does not go negative |
| Runs after the asynchronous side catches up | consumer/relay: `command` with a wait (`sleep 5; psql …`) |
| Starts from a known state | setup `command` at the start of `faults` (without `undo`) that resets the rows of the key used |

## Duplicate request (double click, client retry, gateway retry)

**Symptom:** two identical orders/charges/transfers seconds apart; "I was charged twice" complaint; correlation with timeouts in the mobile app or with gateway/ingress retries.

**How to inject:** the load itself: the same POST N times in parallel. Run it twice: `idempotency_key: none` (the before, shows the problem) and `idempotency_key: same` (the after).
```yaml
faults: []
load:
  method: POST
  path: /orders
  headers: {Content-Type: application/json}
  body: {customerId: c-1, cartId: car-77, amount: 100}
  requests: 20
  concurrency: 20
  idempotency_key: same
assertions:
  expect_status: [200, 201, 409]
invariants:
  - name: one order per cart
    sql: "select count(*) from orders where cart_id = 'car-77'"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 1
```

**What breaks without protection:** 20 orders. With "check-then-act" (`if (!repo.existsByCartId(id)) repo.save(...)`), the 20 threads read "does not exist" before any of them writes: still 20 (or 2–5, which is worse because it looks rare).

**Correct pattern:** two complementary layers (`java-spring.md` §6, `templates/patterns/idempotency/`):
1. **Idempotency-Key with the stored response.** Table `idempotency_key(key pk, request_hash, status, response_status, response_body, created_at)`. The `insert … on conflict do nothing` (or the PK's `DataIntegrityViolationException`) is the lock. On conflict: same hash + `DONE` → returns the stored response (same status and body); same hash + `IN_PROGRESS` → 409 with `Retry-After`; different hash → 422. TTL of 24 h with cleanup.
2. **Unique constraint on the natural key** (`unique(cart_id)` on `orders`, `unique(order_id)` on `charge`). Catches what the key does not: a client that does not send the key, or sends a new one per attempt.

Two ways of positioning the key record, choose consciously:
- **Same transaction as the effect:** the second insert with the same PK **waits** for the first one to commit (Postgres blocks on the unique index) and then gets the conflict and reads `DONE`. Simple and atomic; holds a connection while it waits.
- **Its own transaction before the effect:** releases fast with 409, but a crash leaves `IN_PROGRESS` forever: it needs `locked_until` (lease) and resumption.

**Common mistake when applying it:** checking "does it exist?" and then inserting (race); storing the key without storing the response (the retry gets a 409/error instead of the created order, and the client creates another one); accepting the same key with a different payload; a key without a TTL; a key without a scope (`key` alone as PK lets one client collide with another — use `(customer_id, key)`); dedupe in memory/Redis without persisting it together with the effect.

**How to verify:** with `same`: invariant = 1 and all 2xx responses return the same `id`; with `none`: invariant = 1 through the business unique (the others get a handled 409/422, not a 500). Integration test with `CountDownLatch` (`java-spring.md` §10).

## Client timeout with success on the server

**Symptom:** the client gets a timeout, redoes the request, and the operation happens twice; or the client shows "failed" and the end customer was charged. It is the most treacherous case because each side "did the right thing".

**How to inject:** put the **app** behind a Toxiproxy proxy (`app`, listening on 18080) and delay only the response: the request arrives, the server commits, the response takes longer than the client's timeout, and the client redoes it.
```yaml
target: http://localhost:18080          # app through Toxiproxy's "app" proxy
faults:
  - type: toxic
    proxy: app
    toxic: latency
    stream: downstream                  # only the response is delayed; the effect has already happened
    attributes: {latency: 3000}
load:
  method: POST
  path: /payments
  body: {orderId: p-9, amount: 100}
  requests: 5
  concurrency: 1
  client_timeout_s: 1
  retries: 2
  idempotency_key: same                 # compare with none
assertions:
  max_error_rate: 1.0                   # the client will see a timeout; what matters is the invariant
invariants:
  - name: one charge for p-9
    sql: "select count(*) from charge where order_id = 'p-9'"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 1
```

**What breaks without protection:** each attempt creates a charge (up to 15 here). Removing the retry does not solve it: the client does not know whether it paid and the user clicks again.

**Correct pattern:** idempotency on the server (previous section) + a key **stable across attempts** generated before the first send; on the client side, on receiving a timeout, redo with the **same** key (safe) or query the status (`GET /payments?orderId=p-9`) before deciding. A server that receives a deadline (`overload.md` "Propagated timeouts") does not start a new effect when the deadline has already passed.

**Common mistake when applying it:** blind retry of an operation that has already been done; generating `UUID.randomUUID()` as the key inside the method with `@Retry` (each attempt is "new"); treating a timeout as a definitive failure and marking the order as `FAILED` (the payment exists); client timeout shorter than the server's normal p99 (creates the scenario by itself, every day).

**How to verify:** invariant = 1 with `same`; with `none` it must show > 1 in the "before" (proves that the scenario reproduces it); the response of the second attempt that gets through is identical to the first.

## Redelivered Kafka message

**Symptom:** balance greater than the sum of the entries; duplicate e-mail/push; stock decremented twice, always near a deploy, restart or rebalance.

**How to inject:** real redelivery (kill the consumer in the middle of the batch; when it comes back, the partition delivers again from the last committed offset) or republish the same event.
```yaml
faults:
  - type: kafka-publish
    broker: localhost:9092
    topic: payments
    via: docker:kafka
    messages:
      - {key: account-1, value: '{"eventId":"e-1","accountId":"account-1","amount":100}'}
      - {key: account-1, value: '{"eventId":"e-2","accountId":"account-1","amount":50}'}
    repeat: 2
  - type: docker
    action: kill
    container: app-worker
    when: during
    delay_s: 1
invariants:
  - name: balance = sum of the entries
    sql: "select count(*) from account a where a.balance <> (select coalesce(sum(l.amount), 0) from ledger_entry l where l.account_id = a.id)"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
  - name: each event applied once
    sql: "select count(*) - count(distinct event_id) from ledger_entry"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
```

**What breaks without protection:** a listener with `account.setBalance(account.getBalance() + amount)` applies it on each delivery.

**Correct pattern:** idempotent consumer: `processed_messages(event_id unique)` (or `unique(event_id)` on the effect's own table, such as `ledger_entry`) written **in the same transaction** as the effect, with the offset committed by the container after the listener (`java-spring.md` §4, `templates/patterns/inbox/`). Even better when the model is naturally idempotent: a ledger (inserts a single entry per event, derived balance) instead of an increment; upsert by key; conditional update by state.

**Common mistake when applying it:** dedupe in memory or Redis with a TTL; offset commit before the effect (`AckMode.MANUAL_IMMEDIATE` with `ack.acknowledge()` at the beginning, `enable.auto.commit: true`); `balance = balance + x` without dedupe; processed record in a transaction separate from the effect (a crash between the two duplicates or loses); `eventId` missing from the event (the consumer generates a random one and never deduplicates); deduplicating by `offset` (republishing through the outbox generates a new offset for the same event).

**How to verify:** the two invariants above; total of `processed_messages` = number of distinct `eventId`s published.

## Out-of-order events

**Symptom:** the final state regresses: a cancelled order shows up as paid, an old price overwrites the new one; does not reproduce under low load.

**How to inject:** publish v2 before v1 (`order: reverse`), or the same aggregate with different keys (they go to different partitions and are consumed in parallel).
```yaml
faults:
  - type: kafka-publish
    broker: localhost:9092
    topic: order-status
    via: docker:kafka
    messages:
      - {key: p-1, value: '{"eventId":"e-1","orderId":"p-1","status":"PAID","version":2}'}
      - {key: p-1, value: '{"eventId":"e-2","orderId":"p-1","status":"CANCELLED","version":3}'}
    order: reverse
invariants:
  - name: final state is that of the highest version
    sql: "select count(*) from orders where id = 'p-1' and status = 'CANCELLED' and version = 3"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 1
```

**What breaks without protection:** "last one to arrive wins".

**Correct pattern:** partition key = aggregate id (ordering guaranteed in the partition, `messaging.md`); **version or sequence in the event**, assigned by whoever owns the aggregate. After that, it depends on the type of event:
- **State event** (carries the full state): apply only if it is newer and discard the obsolete one: `update orders set status = :s, version = :v where id = :id and version < :v`.
- **Delta event** (`+50`, `item added`): needs all of them, in order. If `seq = n + 2` arrived and the last one applied is `n`, park it (pending table or retry topic) until `n + 1` arrives.
- **State transition**: validate the transition (`where status in (:validPrevious)`); an invalid transition goes to analysis, it does not overwrite.

**Common mistake when applying it:** trusting the event's timestamp (clocks of different producers, `network-infra.md` "Clock skew"); applying the "last one to arrive"; version generated by the consumer; discarding an "obsolete" delta (loses money).

**How to verify:** the invariant above; for deltas, a final balance equal to the sum regardless of the publication order.

## Concurrent update (lost update, oversell)

**Symptom:** we sold 52 units of an item with a stock of 50; the reservation counter does not match the stock; one user's edit "disappears" after another one saved.

**How to inject:** N concurrent requests on the same resource. Initial stock 50, 100 attempts to reserve 1.
```yaml
faults:
  - type: command
    run: "psql postgresql://app:app@localhost:5432/app -c \"delete from reservation where product_id = 42; update stock set quantity = 50 where product_id = 42\""
load:
  method: POST
  path: /products/42/reservations
  body: {qty: 1}
  requests: 100
  concurrency: 50
  idempotency_key: unique
assertions:
  expect_status: [201, 409]
invariants:
  - name: stock never negative
    sql: "select quantity from stock where product_id = 42"
    dsn: postgresql://app:app@localhost:5432/app
    expect_min: 0
  - name: conservation (stock + reservations = 50)
    sql: "select (select quantity from stock where product_id = 42) + (select count(*) from reservation where product_id = 42)"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 50
```

**What breaks without protection:** `findById` → `setQuantity(q - 1)` → `save` in `READ COMMITTED` (Postgres default): two transactions read 10, both write 9; a reservation was created without decrementing stock (conservation breaks even without going negative). `synchronized` does not help with 2 replicas.

**Correct pattern** (`java-spring.md` §7):
- **Atomic conditional update** when the rule fits in an expression: `update stock set quantity = quantity - :q where product_id = :id and quantity >= :q`; 0 rows = insufficient (409). No prior read, no retry.
- **`@Version` (optimistic lock) + retry** when the rule needs the loaded entity; retry on `ObjectOptimisticLockingFailureException` **outside** the transaction, few attempts with jitter; exhausted → 409.
- **Pessimistic lock** (`@Lock(PESSIMISTIC_WRITE)` + `jakarta.persistence.lock.timeout`) only for high contention on a hot record, with a timeout and lock ordering.
- **Lost update between users (editing):** the version goes to the client (`ETag`) and comes back (`If-Match`); diverged → 412.

**Common mistake when applying it:** `findById` → change → `save` without a version; `@Version` without handling the conflict (becomes a 500); building the entity from the DTO with a null `version` and calling `save` (the `merge` overwrites without checking); retrying the conflict inside the transaction that has already failed; raising isolation to `SERIALIZABLE` without a retry on `40001`.

**How to verify:** the two invariants; number of 201s = exactly 50; integration test with `CountDownLatch` asserting conservation.

## Partial flow across services (partial saga)

**Symptom:** customer charged and order not confirmed; stock reserved for an order that will never ship; support fixing it "by hand".

**How to inject:** kill the service between saga steps (`consistency.md` "Failure in the middle of a flow"), or make it respond 503 at the compensation step to test compensation under failure.
```yaml
faults:
  - type: docker
    action: kill
    container: stock-service
    when: during
    delay_s: 2
invariants:
  - name: charge without a confirmed order has a refund
    sql: "select count(*) from charge c join orders o on o.id = c.order_id where o.status = 'CANCELLED' and c.status = 'APPROVED'"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
```

**What breaks without protection:** steps applied without compensation; or compensation applied twice (double refund) when it is redone after a crash.

**Correct pattern:** saga with explicit states and idempotent compensation (technical detail, per-step decision and other scenarios in `consistency.md`; code in `templates/patterns/saga/`). From the business point of view, decide and write down: which step is the **point of no return** (after it you only move forward, retrying until it works); what the user sees in the intermediate states (`PROCESSING`, not `CONFIRMED`); what the timeout of each state is and who is notified; semantic compensation (refund, reservation cancellation) instead of an "undo" that erases history.

**Common mistake when applying it:** compensation that is not idempotent; "ghost" state (order `CONFIRMED` before the payment is approved, to "improve the UX"); compensating a step that did not happen; confirmation e-mail sent before the point of no return.

**How to verify:** the invariant above + "no saga in an intermediate state beyond the timeout" + "at most 1 refund per charge".

## Illusory exactly-once

**Symptom:** the team turned on "exactly-once" and there are still duplicates in the database or repeated HTTP calls.

**How to inject:** duplicate + crash in the middle of processing (the two sections above together): `kafka-publish` with `repeat: 2` and `docker kill` of the consumer with `when: during`.

**What breaks without protection:** the expectation. What each mechanism guarantees:

| Mechanism | Guarantees | Does not guarantee |
|---|---|---|
| `enable.idempotence=true` (producer) | a producer retry does not duplicate in the broker | redelivery to the consumer; relay/outbox duplicate |
| Kafka transactions (`spring.kafka.producer.transaction-id-prefix`) + consumer `isolation.level: read_committed` | read-process-write **only within Kafka**: offset and output messages commit together | database write, HTTP call, e-mail done in the listener (they run again on abort/redelivery) |
| `@Transactional` on the listener with DataSource + Kafka | best-effort synchronization (one commit after the other) | atomicity: a crash between the two commits = duplicate or loss |

**Correct pattern:** use Kafka transactions when the effect is only producing to another topic (stream processing). For any external effect, idempotency: inbox in the same database transaction, idempotency key on the HTTP call derived from the `eventId`.

**Common mistake when applying it:** thinking that `enable.idempotence` solves the duplicate in the consumer; turning on transactions in the producer and forgetting `read_committed` in the consumers (they read messages from aborted transactions); using `ChainedKafkaTransactionManager` (deprecated) as if it were 2PC.

**How to verify:** the invariants of "Redelivered Kafka message" with the crash active; call count in WireMock per `eventId` > 1 with effect = 1 at the provider (idempotency key working).

## Fallback that fakes success

**Symptom:** `CONFIRMED` orders without a payment, discovered in reconciliation; "available" stock coming from cache for a sold-out item.

**How to inject:** take down the critical dependency with the CB and the fallback active.
```yaml
faults:
  - type: proxy-down
    proxy: payment
invariants:
  - name: no confirmed order without an approved payment
    sql: "select count(*) from orders o where o.status = 'CONFIRMED' and not exists (select 1 from payment g where g.order_id = o.id and g.status = 'APPROVED')"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
```

**What breaks without protection:** a `fallbackMethod` that returns `Payment.approved()` so as "not to lose the sale".

**Correct pattern:** explicit degradation: accept the order as `PAYMENT_PENDING` and process it when the dependency comes back (with idempotency), or a clear 503. Deciding which degradation is acceptable belongs to the business: record it in the report as an open item if it has not been decided.

**Common mistake when applying it:** fallback on `Throwable`; a fallback that returns `null` and the caller interprets it as "ok".

**How to verify:** the invariant above; `PAYMENT_PENDING` orders are reprocessed down to 0 after `finally`.

## Summary

| Failure | How to inject | Correct pattern | Common mistake |
|---|---|---|---|
| Duplicate request | `load.idempotency_key: same/none`, high concurrency | Idempotency-Key with stored response + unique on the natural key | check-then-act; key without response; no TTL |
| Timeout with success on the server | toxic `latency` downstream on the app + `client_timeout_s` + `retries` | idempotency on the server + stable key + status query | blind retry; new key per attempt |
| Kafka redelivery | `kafka-publish repeat` + `docker kill` of the consumer | inbox/unique `event_id` in the same transaction; ledger/upsert | in-memory dedupe; offset before the effect |
| Out of order | `kafka-publish order: reverse`, different keys | key per aggregate + version; discard the obsolete; park the delta | timestamp; last one to arrive |
| Lost update / oversell | concurrent load on the same resource | conditional update; `@Version` + retry; `If-Match` | `findById` → `save` without a version |
| Partial saga | `docker kill` between steps | explicit states, idempotent compensation, point of no return | non-idempotent compensation; ghost state |
| Illusory exactly-once | duplicate + crash | Kafka transactions only Kafka→Kafka; idempotency for the rest | `enable.idempotence` "solves it" |
| Fallback that fakes success | `proxy-down` with CB + fallback | pending state or explicit 503 | `Payment.approved()` in the fallback |
