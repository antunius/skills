# Resilience patterns — when to use, when NOT to use, anti-pattern

Choose the pattern by the **symptom observed in the experiment**, not from the list. A pattern applied without need adds latency, state and a new failure mode.

## Symptom → pattern map

| Symptom | Main pattern | Complements |
|---|---|---|
| Threads stuck waiting for a slow dependency | Timeout | Bulkhead, Circuit breaker |
| Transient failure (blip, occasional 503, deadlock) | Retry with backoff + jitter | Idempotency mandatory |
| Dependency degraded for minutes taking its caller down | Circuit breaker | Fallback, Bulkhead |
| One slow dependency exhausts the whole service's pool | Bulkhead | Timeout |
| Overloaded client/dependency | Rate limiter / Load shedding | Backpressure, Retry budget |
| Duplicate effect after a retry/double click | Idempotency key | Unique constraint |
| Message processed twice | Idempotent consumer (inbox) | Upsert, aggregate version |
| Database and event diverge | Transactional outbox | Idempotent consumer on the other side |
| Flow across services stops midway | Saga with compensation | Explicit states, saga timeout |
| Redelivery repeats remote calls despite the inbox | Saga started in the inbox transaction | Idempotency key per step |
| Redone batch repeats the first items | Progress + key per item | DLT per item |
| Lost concurrent update / oversell | Optimistic lock / conditional update | Retry on conflict |
| Scheduled job repeated by every replica | Claim per item (`skip locked` + lease) | Idempotency key per item, ShedLock |
| Lock expired and the old owner still writes | Fencing token checked on the write | Unique constraint on the effect |
| Request lost on deploy | Graceful shutdown + readiness | Idempotency for the client's retry |
| Poison message blocks the partition | DLT + retry topic | Alert on non-empty DLT |

## Catalog

### Timeout
- **Use:** on every I/O call, without exception. Short connect (≈ 0.5–2 s), read from the dependency's healthy p99 × 2–3.
- **Do not use:** a timeout longer than the caller's (the work goes on after nobody is waiting).
- **Anti-pattern:** one giant global timeout "so it does not fail"; a connect timeout only, without read; Resilience4j's `TimeLimiter` on a blocking call believing it cancels the thread (it only stops waiting — the I/O goes on; the real timeout is in the HTTP client/driver).

### Retry with exponential backoff + jitter
- **Use:** transient failures (connect refused, 502/503/504, reset, deadlock/serialization failure) in an **idempotent** operation.
- **Do not use:** on 4xx (except 408/429), on a business error, on an operation with an effect and no idempotency key, when the dependency is down for minutes (that is circuit breaker territory).
- **Anti-pattern:** retry in every layer (exponential multiplication); no jitter (all clients come back together = retry storm); retry inside an open transaction holding a lock; empty `retryExceptions` (retries on everything, NPE included).

### Circuit breaker
- **Use:** a dependency that degrades for periods; you want to fail fast and give it room to come back. Configure by failure rate **and** slow call rate (`slowCallRateThreshold`).
- **Do not use:** on a call whose error is a business one (`ignoreExceptions` for 4xx/validation); with volume so low that `minimumNumberOfCalls` is never reached (it never opens).
- **Anti-pattern:** a CB without a metric/alert (open and nobody knows); one CB for several different dependencies (one slow one opens it for all); a fallback that hides that the CB is open in a critical flow.

### Bulkhead
- **Use:** isolating dependencies so that a slow one does not consume all the threads/connections. Semaphore (default) for synchronous calls; thread pool for real isolation.
- **Do not use:** with a limit larger than the real pool (Tomcat 200, Hikari 10 → a bulkhead of 50 on the database protects nothing).
- **Anti-pattern:** bulkhead without a timeout (the slots get stuck all the same); long `maxWaitDuration`.

### Rate limiter / Load shedding / Backpressure
- **Use:** protecting a dependency with a quota (rate limiter on the client), protecting the service itself by rejecting early with 503/429 when saturated (load shedding), reducing consumption when the downstream cannot keep up (backpressure: pause the consumer, limit `max.poll.records`, bounded queues).
- **Do not use:** an unbounded queue "so nothing is lost" (it becomes infinite memory and infinite latency).
- **Anti-pattern:** rejecting after the expensive work has already been done; 503 without `Retry-After`.

### Fallback / degradation
- **Use:** when there is a degraded response **acceptable to the business**: estimated shipping, generic recommendations, cached data marked as stale, order accepted as `PENDING` to be processed later.
- **Do not use:** for payment, balance, stock or authorization — faking success creates an inconsistency worse than the error.
- **Anti-pattern:** a fallback that silently returns `null`/an empty list; a fallback that calls another equally fragile dependency; a fallback catching `Throwable` (hides bugs).

### Idempotency key (API)
- **Use:** every POST/PATCH with an effect that the client may repeat (payment, order, transfer). The client generates the key; the server stores key + payload hash + status + response.
- **Do not use:** as a substitute for a business unique constraint — they are complementary.
- **Anti-pattern:** `if (!repo.existsByKey(k)) save(...)` without a unique constraint (race); storing the key but not the response (the retry does not get the same result); accepting the same key with a different payload; a key without a TTL.

### Idempotent consumer (inbox)
- **Use:** every consumer with an effect. Table `processed_messages(event_id unique)` written **in the same transaction** as the effect; or a naturally idempotent effect (upsert by key, `set status = X where status = Y`).
- **Do not use:** dedupe only in memory/cache (a restart or rebalance loses it).
- **Anti-pattern:** committing the offset before the effect (loses the message); effect first and the processed mark in another transaction (duplicates); `balance = balance + amount` without dedupe.

### Transactional outbox
- **Use:** when the state change and the event publication must happen together. Writes the event to an `outbox` table in the same transaction; a relay (poller or CDC/Debezium) publishes and marks it.
- **Do not use:** for an event purely internal to the process (use `@TransactionalEventListener(AFTER_COMMIT)` if losing it in a crash is acceptable).
- **Anti-pattern:** a relay without idempotency on the consumer side (the relay publishes at least once); an outbox without cleanup; `kafkaTemplate.send` inside `@Transactional` believing it is atomic with the database.

### Saga
- **Use:** a business flow that crosses services without a distributed transaction. Orchestrated (a coordinator with state) when the flow is complex; choreographed (events) when it is short.
- **Do not use:** when the flow can be kept in a single service/transaction; for a single remote effect (outbox or `PENDING` + key is enough); for an accessory step such as e-mail (outbox). Dozens of steps, human waits or waits of days: a workflow engine (Temporal, Camunda).
- **How:** compensable → point of no return → retriable. Per-step decision in `faults/consistency.md`; code in `templates/patterns/saga/`.
- **Anti-pattern:** `try/catch` with an in-memory `compensate()`; treating a timeout as "it did not happen"; non-idempotent compensation; no timeout (saga stuck forever in `AWAITING_PAYMENT`); implicit states (booleans scattered around).

### Optimistic lock / conditional update
- **Use:** concurrent read-modify-write: `@Version` on the entity + retry on `OptimisticLockingFailureException`, or an atomic conditional update (`update stock set qty = qty - :n where id = :id and qty >= :n`, checking affected rows).
- **Do not use:** pessimistic lock by default (holds a connection and creates deadlocks); `synchronized` (does not work with 2 instances).
- **Anti-pattern:** `findById` → `setQty(getQty() - n)` → `save` without a version; `@Version` without handling the conflict (becomes a 500).

### Job coordination
- **Use:** every `@Scheduled` with an effect in a service that may have more than one instance. In this order: claim per item (`for update skip locked` + lease + token), ShedLock, lease with a fencing token. Decision in `faults/coordination.md`; code in `templates/patterns/scheduled-job/`.
- **Do not use:** a lock when the work divides into rows, or when a unique constraint already prevents the second effect; a job that only deletes expired rows needs nothing.
- **Anti-pattern:** trusting a lock with an expiration to protect money; `synchronized` or a flag in memory; the remote call inside the transaction that holds the row; a new idempotency key on every attempt.

### Graceful shutdown + probes
- **Use:** `server.shutdown=graceful` + `spring.lifecycle.timeout-per-shutdown-phase`; readiness becomes `OUT_OF_SERVICE` on receiving SIGTERM; short `preStop` for the load balancer to remove the pod; liveness with the app's internal state only.
- **Anti-pattern:** liveness checking database/Redis/Kafka (the dependency goes down → every pod restarts in a loop); `terminationGracePeriodSeconds` shorter than the drain time.

### DLT + retry topic
- **Use:** a message that fails repeatedly must not block the partition: `DefaultErrorHandler` with `DeadLetterPublishingRecoverer` or `@RetryableTopic`; non-recoverable exceptions (deserialization, validation) straight to the DLT.
- **Anti-pattern:** infinite retry on the same message (partition stopped, lag growing); a DLT without an alert and without a reprocessing procedure.

### Cache stale / tolerant reader / contract test
- **Stale-while-error:** serve the last good value when the origin fails, marked as stale and with a maximum age.
- **Tolerant reader:** ignore unknown fields (`FAIL_ON_UNKNOWN_PROPERTIES=false`, default in Spring Boot), handle unknown enums; a **contract test** (Spring Cloud Contract/Pact) catches a break before the deploy.

## Composition (order matters)

Order of the Resilience4j aspects in Spring Boot (from outside in): **Retry ( CircuitBreaker ( RateLimiter ( TimeLimiter ( Bulkhead ( call ) ) ) ) )**. Consequences:
- Each retry attempt goes through the CB: with the CB open, the retry receives `CallNotPermittedException` — include it in the retry's `ignoreExceptions` so as not to try again against the open circuit.
- A `fallbackMethod` acts at the layer that declares it, and the layers outside it see a success. With a retry, declare it on the `@Retry`: on the `@CircuitBreaker` it answers the first failure and the retry never happens (unless it takes only `CallNotPermittedException`).
- Time budget: `maxAttempts × timeout + sum of the backoffs < caller's timeout`.
