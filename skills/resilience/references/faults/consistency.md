# Consistency failures between database, events and services

Without a distributed transaction, every operation that touches more than one system (database + Kafka, service A + service B) has a window in which one side has changed and the other has not. The failure here does not produce an HTTP error: it produces **diverging state** that someone discovers days later. That is why every scenario in this file is verified by an invariant, not by error rate. Concurrency and duplicate requests are in `business-rules.md`; the Kafka mechanics in `messaging.md`.

## Dual write (database + event)

**Symptom:** the order exists and no downstream service heard about it (lost event); or a downstream service processed an order that does not exist in the database (phantom event). Shows up as "sometimes the e-mail does not go out", "invoice for a nonexistent order".

**How to inject:** take down the broker mid-load (the `save` succeeds, the `send` fails), or an exception after the `send` and before the commit (phantom event).
```yaml
faults:
  - type: docker
    action: stop
    container: kafka
    when: during
    delay_s: 2
load: {method: POST, path: /orders, body: {customerId: c-1, amount: 100}, requests: 200, concurrency: 10, idempotency_key: unique}
invariants:
  - name: every order has a published event
    command: "docker exec consumer-db psql -U app -tAc \"select (select count(*) from orders) - (select count(*) from received_order)\""
    expect: 0
```
Phantom event: Chaos Monkey with `exceptionsActive` on the `@Repository` called after the `send` inside the `@Transactional`.

**What breaks without protection:**
- `save` → `send` outside the transaction: crash/broker down between the two = lost event.
- `send` inside the `@Transactional`: the event leaves before the commit; rollback = phantom event. The consumer may even read the event and query the order before the commit (and not find it).
- `@TransactionalEventListener(AFTER_COMMIT)` publishing to Kafka: crash after the commit = lost.

**Correct pattern:** transactional outbox: event written to the `outbox` table in the same transaction as the state; a relay (poller with `for update skip locked` or Debezium/CDC) publishes with the aggregate's key and sets `published_at` (`java-spring.md` §5, `templates/patterns/outbox/`). The consumer is idempotent, because the relay publishes at least once.

**Common mistake when applying it:** a relay that sets `published_at` before the `send` is confirmed (loses it); a relay without ordering by `id` per aggregate (out of order); several relay instances without `skip locked` (mass double publishing); an outbox without cleanup (the table grows until the relay's query becomes slow); trusting a Kafka transaction for atomicity with the database (it does not exist, see `business-rules.md` "Illusory exactly-once").

**How to verify:** invariants "every order has an event" and "no event without an order" = 0 after the relay catches up (give it time: `command` with a retry or `sleep` before the count); `select count(*) from outbox where published_at is null and created_at < now() - interval '1 minute'` = 0.

## Failure in the middle of a flow across services

**Symptom:** order stuck in `AWAITING_PAYMENT` for hours; stock reserved for a cancelled order; customer charged and order not confirmed. No alert, because nothing gave a 500.

**How to inject:** kill the next step's service during the load (between stock reservation and charge, for example), or leave it returning 503.
```yaml
faults:
  - type: docker
    action: kill
    container: payment-service
    when: during
    delay_s: 3
load: {method: POST, path: /orders, body: {customerId: c-1, sku: A, qty: 1, amount: 100}, requests: 100, concurrency: 5, idempotency_key: unique}
invariants:
  - name: no confirmed order without an approved payment
    sql: "select count(*) from orders o left join payment g on g.order_id = o.id and g.status = 'APPROVED' where o.status = 'CONFIRMED' and g.id is null"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
  - name: no reservation stuck on a cancelled order
    sql: "select count(*) from reservation r join orders o on o.id = r.order_id where o.status = 'CANCELLED' and r.status = 'ACTIVE'"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
```

**What breaks without protection:** orchestration as a sequence of HTTP calls inside a method: an exception at step 3 leaves steps 1 and 2 applied; a crash leaves no record of where it stopped. The scanner reports it as `RES-CONS-02`.

| Entry | Failure at step 7 of 10 | What makes it worse |
|---|---|---|
| Endpoint | steps 1–6 applied, client gets a 500 | the client redoes it and steps 1–6 run again |
| Consumer, inbox in the same transaction | the rollback also erases the inbox record | redelivery repeats steps 1–6 (charges again) |
| Consumer, inbox in another transaction | the message is already marked as processed | redelivery is ignored and the flow is left halfway |
| Consumer, attempts exhausted | the message goes to the DLT | steps 1–6 stay applied; reprocessing the DLT repeats them |

The inbox protects effects **in the same database**. For remote calls it can only protect the creation of the saga.

**Decide step by step, before writing code.** Not everything needs a saga:

| Question about the step | Answer | What to use |
|---|---|---|
| Is everything in the same database? | yes | a local transaction; no saga |
| Is it a single remote effect + a local write? | yes | outbox, or `PENDING` → call with a key → `COMPLETED`; no saga |
| Can it be undone? (reservation, hold) | yes | compensable step, **before** the point of no return |
| Is it the step that is expensive or hard to undo? (charge) | yes | point of no return: after it you only move forward |
| Must it finish, and the destination does not refuse? (delivery, invoice) | yes | retriable step, **after** the point of no return |
| Can the destination refuse for good? | yes | never after the point of no return: validate or pre-reserve before it |
| Can it not be undone and is it accessory? (e-mail, push) | yes | outbox at the last step; its failure does not take down the flow |

The order becomes: compensable → point of no return → retriable. Just reordering the steps already eliminates a good part of the compensations.

**Correct pattern:** saga with explicit persisted states (`CREATED → STOCK_RESERVED → PAID → CONFIRMED`, and `COMPENSATING → CANCELLED`); each step and each compensation idempotent (call with an idempotency key derived from `sagaId + step`); saga timeout (a job that finds sagas stopped beyond the SLA and resumes or compensates); orchestrated when there are more than 3 steps or decisions, choreographed when it is short. The endpoint or listener only writes order + saga (and inbox) in one transaction and responds (202); a worker executes the steps. Code in `templates/patterns/saga/` and `java-spring.md` §5.1; business view in `business-rules.md` "Partial flow"; scenarios `saga-step-fails.yaml` and `saga-crash-between-steps.yaml`.

**Common mistake when applying it:** compensation that is not idempotent (refund executed twice); compensation that assumes the step happened (refunding a charge that never existed → error → saga stuck in `COMPENSATING`); saga state only in memory; no timeout (saga stopped forever); a `try/catch` that calls `compensate()` without writing state (a crash during the compensation loses everything); writing the step only after the call (after the crash nobody knows that it went out).

**How to verify:** after the kill and the restart, run the resumption job (or wait) and check: no intermediate state older than the timeout (`select count(*) from saga where status not in ('COMPLETED','COMPENSATED') and created_at < now() - interval '5 minutes'` = 0) and the invariants above.

## Several databases in the same consumer

**Symptom:** the order is in one database and the entry is missing in the other, or appears twice; the message went to the DLT with half of the steps applied.

**How to inject:** make each step fail, one at a time: `resilience/flows/<flow>.yaml` and `test.sh --flow <flow>` (`injectors.md` §9).

**What breaks without protection:** `@Transactional` opens a transaction in **one** transaction manager. The other database, Redis, Mongo and S3 commit each write on the spot, and the rollback does not reach them. When step 7 fails, the first database goes back and the others keep steps 1–6; the redelivery applies them again. The scanner reports it as `RES-CONS-06`, and `--flows` shows which transaction covers each step.

**Correct pattern,** from the cheapest to the most expensive:

| Situation | What to use |
|---|---|
| All the steps can go to the same database | one transaction with the inbox; nothing else |
| The other stores accept a unique key | idempotent write per step (`unique (message_id, step)`, upsert by key, `SET` instead of `INCR`) and let the redelivery repeat everything: `templates/patterns/idempotent-steps/` |
| A step is expensive or cannot repeat | inbox + progress per step: before each step check whether it is done, and record it in the **same** database and transaction as the step's effect |
| A step can be left for later | outbox in the first database; another consumer applies the step |
| A step can be refused, or has to be undone | saga (`templates/patterns/saga/`) |

Reordering helps: what may be refused first, what cannot be undone last, and the commit of the main database at the end only if all the previous steps are idempotent.

**Common mistake when applying it:** `ChainedTransactionManager` or a second `@Transactional` seen as atomic (a crash between the two commits still splits them); recording the progress in a database other than the one of the effect (the crash falls between the two); an inbox in the first database that commits before the others (the redelivery is ignored and the flow stays halfway); `INCR` or `insert` without a key in a step that repeats; XA for a store that does not support it.

**How to verify:** all the scenarios of the flow `HELD`: each effect exactly once after failure, crash and redelivery, and no `SILENT SUCCESS`. Keep it proven with one test per step (`java-spring.md` §10). `RES-CONS-06` and `RES-CONS-02` keep showing up after an idempotent-steps fix: the scanner counts writes and does not see that they can be repeated. Close them with the tests and the scenarios, not with the scanner.

## Unknown result and failing compensation

**Symptom:** charge made and order cancelled; double refund; a reservation that "comes back to life" after the cancellation; saga stopped in `COMPENSATING`.

**How to inject:** lost response: toxic `latency` or `timeout` (`stream: downstream`) on the partner's proxy, longer than the read timeout. Failing compensation: WireMock 503 on the refund/cancellation endpoint together with 422 on the next step.
```yaml
faults:
  - {type: toxic, proxy: payment, toxic: timeout, stream: downstream, attributes: {timeout: 0}}   # applies there, the response does not arrive
```

**What breaks without protection:** a timeout treated as "it did not happen" (moves on without refunding, or charges again with another key); compensation executed once and forgotten if it fails.

**Correct pattern:**
- Timeout and 5xx = **unknown**. Repeat with the same key, or query the status by key. Only a business 4xx is "it did not happen".
- Gave up with an unknown result: compensate that step too, by the original key.
- The destination accepts cancelling a key it has never seen, and from then on refuses it. Without that, the delayed original request arrives **after** the cancellation and applies the effect.
- Compensation cannot "fail": it retries with backoff and, once exhausted, becomes `INTERVENTION` with an alert and an owner.

**Common mistake when applying it:** compensating by an id that came in the response (with a lost response it does not exist); 401/403 treated as a business refusal (an expired credential cancels every order); 409 "in progress" treated as a refusal.

**How to verify:** "charge of a cancelled order has a refund" = 0 pending; "at most 1 refund per charge"; `select count(*) from saga where status = 'INTERVENTION'` with an alert.

## Remote call inside the transaction

**Symptom:** with the partner slow, the whole service stops with `Connection is not available` in Hikari; the charge exists at the partner and the payment does not exist in the database.

**How to inject:** latency on the partner (`http-latency.yaml`) with load greater than the pool; and an exception after the call, before the commit (Chaos Monkey on the `@Repository`).
```yaml
faults:
  - {type: toxic, proxy: payment, toxic: latency, attributes: {latency: 3000}}
```

**What breaks without protection:** the database connection is held during the HTTP call (pool of 10 ÷ 3 s = 3 requests/s); the rollback undoes the database and not the partner. The scanner reports it as `RES-CONS-03`.

**Correct pattern:** three steps: a short transaction writes `PENDING` with the key → call outside the transaction → a short transaction writes the result. A job resolves the old `PENDING` ones by querying or repeating by key. If the caller does not need the response, outbox.

**Common mistake when applying it:** moving the call to a private `@Transactional(NOT_SUPPORTED)` method of the same class (self-invocation: the annotation is ignored); calling in `AFTER_COMMIT` without a persisted record (a crash loses the call).

**How to verify:** with the partner at 3 s, `hikaricp.connections.pending` = 0 and endpoints that do not use the partner keep their p99; invariant "no charge at the partner without a local record".

## Partial batch (item 6 of 10 fails)

**Symptom:** reprocessing the file/batch duplicates the first items; one bad item blocks the following ones forever.

**How to inject:** WireMock responding 422 for one item only (`bodyPatterns`), or `docker kill` of the app in the middle of the batch.
```yaml
faults:
  - {type: docker, action: kill, container: chaos-app, when: during, delay_s: 2}
```

**What breaks without protection:** a `for` with a remote write: an exception at item 6 aborts 7–10, and redoing it repeats 1–5. The scanner reports it as `RES-CONS-04`. In a batch listener, an exception without an index redelivers the whole batch.

**Correct pattern:** one progress row per item (`PENDING/DONE/FAILED`) and an idempotent key per item (`batchId:itemId`); the bad item is isolated and the batch goes on. In a batch listener, `BatchListenerFailedException` with the index that failed. If the items are independent, publish one message per item.

**Common mistake when applying it:** a key per batch instead of per item; one transaction for the whole batch; `continue` in the catch without recording which item failed.

**How to verify:** after the kill and the resumption, effects = batch items, no duplicates; with 1 bad item, the other 9 completed and 1 `FAILED`.

## Error swallowed in the middle of the flow

**Symptom:** `CONFIRMED` order without a charge; the log has the error, the client got a 200.

**How to inject:** the partner returning an error (WireMock) and checking the final state, not the HTTP status.
```yaml
faults:
  - {type: wiremock, url: "http://localhost:8089", mapping_file: ../wiremock/mappings/faults/saga-payment-declined.json}
```

**What breaks without protection:** `catch (Exception e) { log.error(...) }` (`RES-CONS-05`), and the same thing in `onErrorResume(e -> Mono.empty())`; a client that returns `false`/`null` when it fails and a caller that does not check it (`RES-CONS-07`); `@Async` or `CompletableFuture` with nobody reading the result, `kafkaTemplate.send()` included (`RES-CONS-08`); a circuit breaker fallback that returns a success object; parallel steps with `allOf` in which one fails and the others have already applied.

**Correct pattern:** an essential step propagates the error or writes `PENDING`/`FAILED`. An accessory step leaves the flow (outbox). Parallel steps are saga steps: every one that started is completed or compensated.

**Common mistake when applying it:** replacing the catch with a retry without idempotency; rethrowing an e-mail error and taking down the sale.

**How to verify:** invariant "no `CONFIRMED` without an `APPROVED` payment".

## Other long-flow scenarios

Go through this list in the `audit` and `fix` of every flow with more than one external effect.

| Scenario | What breaks | Protection | In the `saga/` template |
|---|---|---|---|
| Two instances pick up the same saga | duplicated step | lease + token checked on each write + idempotent destination | yes |
| Client redoes the POST, or the event repeats | two sagas for one order | `unique (type, business_key)` | yes |
| User cancels while the saga is running | cancels and charges at the same time | the cancellation is a request the worker reads between steps | yes, `requestCancellation` |
| Partner down for hours | stuck reservation holding stock | saga deadline: expired before the point of no return, it compensates | yes, `deadline` |
| A step takes down the JVM (OOM) every time | restart loop | counts the attempt before executing | yes |
| Deploy with sagas in progress | a renamed or removed step is orphaned | new type (`order-v2`), keeping the old one until it drains | partial: an unknown type is ignored |
| Listener with 10 HTTP calls | exceeds `max.poll.interval.ms`, rebalance and double execution | the listener only writes the saga | yes |
| Another flow reads the data midway | sells what will be returned | visible `PROCESSING`/`RESERVED` state, respected by whoever reads it | partial: `orders.status` |
| Price or stock changes between steps | charges an amount different from the order's | freeze the values in the payload at the start | yes, `payload` |
| Reprocessing the DLT days later | repeats steps with keys already expired at the partner | business unique at the destination; key TTL > reprocessing window | no: it belongs to the destination |
| Partner responds 200 with an error in the body, or 202 | step taken as completed when it is not | validate the body; 202 = wait for the webhook/query | no: it belongs to the HTTP client |
| Webhook arrives duplicated, out of order or before the response | final state overwritten | inbox + conditional transition (`where status = ...`) | no: see `messaging.md` |

## Retry duplicating an effect across services

**Symptom:** two charges, two reservations, two e-mails for a single user action; correlates with timeouts on the called service.

**How to inject:** latency on the called service greater than the caller's read timeout, with retry active: the first request completes there, the retry repeats it.
```yaml
faults:
  - type: toxic
    proxy: payment
    toxic: latency
    attributes: {latency: 1500}   # > the client's read timeout of 1 s
invariants:
  - name: at most 1 charge per order
    sql: "select coalesce(max(c), 0) from (select count(*) c from charge group by order_id) t"
    dsn: postgresql://app:app@localhost:5433/payments
    expect_max: 1
```

**What breaks without protection:** `@Retry` on the payment client + a POST without idempotency = duplicate charge. It gets worse with retry in several layers (gateway + client + Feign retryer).

**Correct pattern:** idempotency key sent by the caller and stable across attempts (derived from the order, not `UUID.randomUUID()` per attempt), server with the stored response (`java-spring.md` §6); business unique constraint (`unique(order_id)` on `charge`); retry in a single layer.

**Common mistake when applying it:** generating the key inside the method annotated with `@Retry` (each attempt generates a new one); idempotency only on the client; removing the retry and letting the timeout produce an error without a status query (the client does not know whether it charged).

**How to verify:** the invariant above; request count at the called service > 1 for the same order with effect = 1 proves that the retry happened and was absorbed.

## Implicit intermediate states

**Symptom:** "half-ready" records impossible to tell apart from valid ones: an order with `paid = true` and `invoice_issued = false` — is it processing or did it fail?

**How to inject:** Chaos Monkey `killApplicationActive` (or `docker kill`) during the flow and inspection of the database afterwards.
```yaml
faults:
  - type: docker
    action: kill
    container: app
    when: during
    delay_s: 2
```

**What breaks without protection:** scattered booleans do not say where the flow stopped nor whether it is in progress; the repair job does not know what to do.

**Correct pattern:** explicit state machine (enum + valid transitions), with `updated_at`; atomic conditional transition (`update orders set status = 'PAID' where id = :id and status = 'STOCK_RESERVED'`, checking affected rows); `*_PENDING` and `FAILED` states instead of missing data.

**Common mistake when applying it:** an enum without transition validation (any state goes to any state); an intermediate state without an owner to resume it.

**How to verify:** invariant "every record is in a terminal state or in an intermediate one with age < timeout"; invariant "no invalid transition" through a state history table.

## Summary

| Failure | Injector | Pattern | Common mistake |
|---|---|---|---|
| Dual write | `docker stop` kafka with `when: during`; exception after `send` | transactional outbox + relay + idempotent consumer | marking as published before the ack; relay without `skip locked` |
| Partial flow across services | `docker kill` of the next step's service | saga with explicit states, idempotent compensation, timeout | non-idempotent compensation; state only in memory |
| Unknown result | toxic `timeout`/`latency` downstream | same key, query, compensate the unknown | timeout = "it did not happen" |
| Remote call in the transaction | latency + load > pool | `PENDING` → call → result; outbox | self-invocation; `AFTER_COMMIT` without a record |
| Partial batch | 422 on one item; kill midway | progress and key per item | key per batch |
| Swallowed error | 503 at the partner | propagate or write `PENDING`; accessory in the outbox | rethrowing an accessory step's error |
| Retry duplicating an effect | latency > read timeout + retry | stable idempotency key + business unique | key generated per attempt |
| Implicit state | kill during the flow | state machine + conditional transition | enum without transition validation |
