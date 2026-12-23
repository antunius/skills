# Overload and cascading failure

Overload is when the service receives more work than it can finish. The danger is not becoming slow: it is that, without a limit, it accepts everything, queues it, each request takes longer, the clients give up and redo, and the service ends up spending 100% of its capacity on work nobody is waiting for anymore (zero goodput with CPU at maximum). The defense is to refuse early and cheaply, limit queues and make the caller's time count along the whole chain. To measure capacity without failure, use k6/Gatling; here the focus is the behavior **beyond** capacity.

## Traffic spike

**Symptom:** p99 grows without limit; `tomcat_threads_busy_threads` at maximum; connections waiting in `accept-count`; client timeouts on all routes; after the spike passes, the service takes a while to return (accumulated queue).

**How to inject:** load above the measured capacity, with a limited resource to make the test cheaper.
```yaml
faults:
  - type: docker
    action: limit
    container: app
    cpus: "0.5"
    restore_cpus: "2"
load: {method: POST, path: /checkout, body: {orderId: p-1}, requests: 3000, concurrency: 300, client_timeout_s: 2, idempotency_key: unique}
assertions:
  expect_status: [200, 201, 503]
  max_p99_ms: 2000
```

**What breaks without protection:** Tomcat accepts up to `max-connections` (8192) and queues in `accept-count` (100); all requests become slow instead of some failing fast; with virtual threads (`spring.threads.virtual.enabled: true`) there is not even the 200-thread limit: the bottleneck moves to the Hikari pool or to the dependency, with no protection at all.

**Correct pattern:** load shedding: a concurrency limit at the entry and immediate rejection with 503 + `Retry-After` when full, preserving latency for those who got in. In Spring MVC, a semaphore `@Bulkhead` with `max-wait-duration: 0` (or a filter with `Semaphore.tryAcquire()`) on the expensive routes; health and cheap routes outside the limit. Prioritize: reject the less important traffic first (reports, background) before checkout.

**Common mistake when applying it:** rejecting after the expensive work has already been done (heavy authentication, database query); 503 without `Retry-After` (the client redoes immediately); a limit greater than what the database can take; applying the limit and keeping a gateway with automatic retry on 503 (the rejection becomes multiplication, see "Retry storm").

**How to verify:** under the spike, accepted requests keep p99 ≤ target and the excess ones receive 503 in a few ms; at the end of the load p99 returns to the baseline immediately (no accumulated queue).

## Retry storm

**Symptom:** a short dependency failure becomes minutes of unavailability; the traffic received by the dependency is a multiple of the users' traffic; synchronized spikes every N ms (retries without jitter).

**How to inject:** dependency with an intermittent error and clients with retry in several layers; measure the amplification in WireMock.
```yaml
faults:
  - type: wiremock
    url: http://localhost:8089
    mapping:
      request: {method: POST, urlPath: /quotes}
      response: {status: 503}
load: {method: POST, path: /checkout, body: {orderId: p-1}, requests: 100, concurrency: 20, retries: 2}
invariants:
  - name: maximum amplification of 3x on the dependency
    command: "curl -s -XPOST localhost:8089/__admin/requests/count -d '{\"method\":\"POST\",\"urlPath\":\"/quotes\"}' | sed 's/[^0-9]//g'"
    expect_max: 300
```

**What breaks without protection:** client (3 attempts) × service with `@Retry` (3) × Feign `Retryer` (5) = 45 calls per user action; without jitter, everyone comes back at the same instant and the dependency that was recovering goes down again.

**Correct pattern:** retry in **a single layer**, the one closest to the failure that knows about idempotency (`patterns.md` Retry); exponential backoff with jitter; retry budget: a circuit breaker opening on the failure rate cuts the retries when the failure stops being transient (include `CallNotPermittedException` in the retry's `ignore-exceptions`, `java-spring.md` §3); the server returns `Retry-After` and the client respects it. Feign: turn off the `Retryer` (`Retryer.NEVER_RETRY`, the Spring Cloud OpenFeign default) if Resilience4j already retries.

**Common mistake when applying it:** "fixed" jitter (the same random delay drawn once at startup); retry also in the service mesh/ingress without anyone knowing; inverting the aspect order (CB outside the retry, by changing `retryAspectOrder`/`circuitBreakerAspectOrder`): the CB then counts only the final result and takes 3× longer to open.

**How to verify:** amplification invariant ≤ `max-attempts` × requests (here, the client's `retries` already simulates the outer layer: the service should not add another); after `finally`, the dependency comes back without a new spike.

## Growing thread queue

**Symptom:** memory rises slowly during the incident; `executor_queued_tasks` (Micrometer) growing; work executed minutes after being requested; OOM at the end.

**How to inject:** load on a route that delegates to `@Async`/`ThreadPoolTaskExecutor` with slow processing.
```yaml
faults:
  - type: chaos-monkey
    actuator: http://localhost:8080/actuator/chaosmonkey
    assaults: {level: 1, latencyActive: true, latencyRangeStart: 2000, latencyRangeEnd: 3000}
    watchers: {service: true}
load: {method: POST, path: /notifications, body: {userId: u-1}, requests: 2000, concurrency: 50}
```

**What breaks without protection:** the default `spring.task.execution.pool.queue-capacity` is unbounded (`Integer.MAX_VALUE`) and with an unbounded queue the pool never goes beyond `core-size`; `Executors.newFixedThreadPool` also uses an unbounded queue. Everything is accepted, nothing finishes on time.

**Correct pattern:** bounded queues with an explicit rejection policy (finite `queue-capacity`; `RejectedExecutionException` → 503, or `CallerRunsPolicy` for natural backpressure on the submitter); work that must survive goes to Kafka/a table, not an in-memory queue; consumers with backpressure (`messaging.md` "Consumer lag").

**Common mistake when applying it:** `CallerRunsPolicy` in an executor used by the Tomcat thread without realizing that the HTTP request ends up executing the whole work; a bounded queue without a metric (silent rejection).

**How to verify:** `executor_queued_tasks` ≤ capacity during the failure; excess requests receive 503 fast; stable heap.

## Slow dependency turning into a cascade

**Symptom:** service C becomes slow; B, which calls C, becomes slow; A, which calls B, goes down. The alert fires on A, which is not to blame. Traces show time waiting at each hop.

**How to inject:** latency on the deepest dependency, with the whole chain in compose; assertions at the edge.
```yaml
faults:
  - type: toxic
    proxy: service-c
    toxic: latency
    attributes: {latency: 5000}
load: {method: GET, path: /a/summary, requests: 300, concurrency: 30, client_timeout_s: 3}
assertions: {max_p99_ms: 1500, max_error_rate: 0.05}
```

**What breaks without protection:** timeouts that grow as you go down the chain (A waits 3 s, B waits 5 s for C): B keeps working for requests A has already abandoned; each level holds threads and connections.

**Correct pattern:** propagated timeouts (deadline): the edge defines the budget and passes on the remaining time (a header such as `X-Request-Deadline` with an absolute instant, or `grpc-timeout`); each hop uses `min(local timeout, deadline - now - margin)` and does not start work if the deadline has already passed. Timeouts decreasing as you go down the chain; bulkhead + CB per dependency at each hop (`http-dependency.md`); fallback at the layer that has an acceptable degradation.

**Common mistake when applying it:** a relative deadline (`timeout: 2s`) passed on without discounting the time already spent; propagating the deadline and ignoring it in the database (the query goes on until `statement_timeout`); equal timeouts at every level (the upper one expires together with the lower one and neither manages to fall back).

**How to verify:** A's p99 ≤ budget with C slow; B stops calling C after the deadline (count at the proxy/WireMock drops); A responds degraded instead of with an error.

## Summary

| Failure | Injector | Pattern | Common mistake |
|---|---|---|---|
| Traffic spike | load above capacity + `docker limit cpus` | load shedding (503 + `Retry-After`), semaphore bulkhead at the entry | rejecting after the expensive work |
| Retry storm | WireMock 503 + retries in layers | retry in one layer, jitter, CB as the budget, `Retry-After` | retry also in the gateway/mesh |
| Growing queue | Chaos Monkey latency on `@Async` | bounded queues + explicit rejection | unbounded default `queue-capacity` |
| Cascade | toxic `latency` on the deep dependency | propagated deadline, decreasing timeouts, bulkhead + CB per hop | relative deadline without discounting |
