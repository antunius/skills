# Errors: what counts, where and with which value

Read when instrumenting any entry/exit point, when defining SLIs and in the `audit`. Without a clear classification, the error rate mixes "the user typed it wrong" with "the database went down", and SLOs and alerts start to lie.

## Contents
1. Classification by protocol and side
2. Special cases
3. Technical error vs business error
4. `error.type` values
5. Exceptions
6. Retries
7. Process failures
8. "Counts toward the SLI?" table
9. Errors in alerts
10. Anti-patterns

## 1. Classification by protocol and side

The same event can be an error on one side and not on the other. A 404 means "the server worked correctly and answered that it does not exist"; for the client that expected the resource, it is a failed call.

| Protocol | Receiver (inbound, `SERVER`/`CONSUMER` span) | Caller (outbound, `CLIENT`/`PRODUCER` span) |
|---|---|---|
| **HTTP** | **5xx = error**. 4xx is not a service error: span with status `Unset`, no `error.type` | **4xx and 5xx = error**; also timeout and connection failure without a status |
| **gRPC** | error: `UNKNOWN`, `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE`, `DATA_LOSS`. The others (`NOT_FOUND`, `INVALID_ARGUMENT`, `PERMISSION_DENIED`…) are not | any status ≠ `OK` |
| **Queue** | processing failure, message sent to the DLQ, poison message (always fails) | failure to publish, acknowledgment (ack) that did not arrive |
| **Database** | — | timeout, deadlock, lost connection, exhausted pool = error. Constraint violation: decide case by case (sometimes it is normal flow, e.g. upsert) |

Span status: mark `Error` only in the error cases above; leave `Unset` for the rest. Avoid marking `Ok` by hand — `Ok` overrides decisions made by lower-level instrumentation.

## 2. Special cases

| Case | Treatment |
|---|---|
| **429 returned by the service itself** (rate limit) | not a service error — it is the protection working. Count it in its own metric (`http.server.request.duration` already has the status; or a rejections counter) |
| **429 received from a dependency** | outbound error (`error.type="429"`); often deserves its own alert (quota) |
| **499 / client cancellation** | the client gave up; does not consume error budget. Record a cancellation `error.type` on the span if useful, but exclude it from the SLI |
| **Timeout** | `error.type="timeout"`, separate from 5xx: the cause and the action are different |
| **Circuit breaker open / fallback** | the request "worked", but the experience got worse. Own metric for fallback usage (`checkout.recommendations.fallback` with a reason) and a span event |
| **Partial success** | GraphQL `200` with `errors[]`, batch with failed items, webhook whose response was ignored: inspect the body and record the error (attribute/event), do not trust the status alone |
| **Swallowed error** | empty `catch`, silent default value: at minimum, a counter + span event + log once. If it is expected, document why |

## 3. Technical error vs business error

- **Technical:** the system failed to do what it should (exception, timeout, dependency down). It goes in `error.type` and counts against the SLO.
- **Business:** the system worked and the answer was "no" — payment declined by the bank, form validation, out of stock, login with the wrong password. It is **not** an `error.type` and does **not** consume error budget. It becomes a business metric with a limited reason attribute:

```
# pseudocode
payments_declined.add(1, {"checkout.decline.reason": "insufficient_funds"})   # closed list
span.set_attribute("checkout.payment.outcome", "declined")
```

A spike in declines is important (it may indicate fraud or an integration bug), but it is a business alert, not a reliability one.

## 4. `error.type` values

Closed list, low cardinality, the same on metric, span and log:

| Situation | Value |
|---|---|
| HTTP error response | the status as a string: `"500"`, `"503"`, `"404"` (the latter only on the client side) |
| gRPC status | the name: `"UNAVAILABLE"` |
| exception | **fully qualified** class name: `"java.net.SocketTimeoutException"`, `"psycopg.errors.DeadlockDetected"` |
| timeout without a specific exception | `"timeout"` |
| anything else | `"_OTHER"` |

Never the exception message (it contains IDs, values, free text). If the language generates anonymous or dynamic classes, normalize to the base class.

## 5. Exceptions

- **On the span:** record the exception as an event (`record_exception`) and set the status to `Error` with a short description. The event carries `exception.type`, `exception.message` and `exception.stacktrace`.
- **In the log:** log **once, at the edge** (HTTP handler, consumer, job) — where the response is decided. Inner layers that rethrow do not log; if they need to add context, they wrap the exception or add attributes to the span.
- **Stack trace** in a single field (`exception.stacktrace`), never in several loose lines and never in a metric.
- **Global handler** for unhandled exceptions: records on the active span, logs, and ensures the telemetry is flushed before the process dies.

```
# bad: every layer logs and rethrows → 3 logs for 1 error, 2 of them without trace_id
repo:     except e: log.error("db failed", e); raise
service:  except e: log.error("service failed", e); raise
handler:  except e: log.error("request failed", e); return 500

# good: only the edge logs; the layers add context to the span
repo:     except e: span.set_attribute("db.collection.name", "orders"); raise
handler:  except e: span.record_exception(e); span.set_status(ERROR)
                    log.error("request failed", error_type=type_name(e)); return 500
```

## 6. Retries

Retries can hide a degraded dependency: the user sees success after 3 attempts and 4 seconds, and no chart shows an error.

- **One span per attempt** (children of the logical span), with `http.request.resend_count` from attempt 2 onward.
- **Metrics for both things:** the final result of the operation (for the SLI) and attempts/failures per attempt (to see the degradation).
- **Exhausted retry** = error with the type of the last error.
- Retries with backoff count toward the latency of the logical operation — check whether the latency SLO takes that into account.

## 7. Process failures

Not every error goes through a handler:

- **Panic / unhandled exception:** global handler (section 5) + restarts metric.
- **OOM kill, SIGKILL:** the process cannot report. Observe from outside: container restarts (`k8s.container.restarts` through the Collector `k8s_cluster`/kube-state-metrics), reason of the last termination.
- **Crash loop:** alert on restarts in a short window (ticket or page depending on criticality).
- **Runtime metrics** (memory, GC, threads) help you see the OOM coming.

## 8. "Counts toward the SLI?" table

Used by `slo.md` to define "good event" and "valid event".

| Class | Counts as a valid event? | Counts as bad? |
|---|:-:|:-:|
| 5xx from the service | yes | **yes** |
| service timeout | yes | **yes** |
| 4xx (except own 429) | yes | no |
| own 429 (rate limit) | no (exclude) | — |
| 499 / canceled by the client | no (exclude) | — |
| business error (decline, validation) | yes | no |
| success through fallback | yes | no for availability; consider a quality SLI |
| partial success (GraphQL with `errors[]`) | yes | **yes** if the failed part is essential to the journey |
| success after retries | yes | no, but the latency counts |
| synthetic traffic/health check | no (exclude) | — |

## 9. Errors in alerts

- Alert on the error **rate** (or the SLO burn rate), not on the absolute count — 50 errors is a lot at 3 a.m. and nothing at 3 p.m.
- Alert when a **new `error.type`** appears right after a deploy (strong sign of a regression).
- Details, windows and minimum traffic volume: `alerting.md`.

## 10. Anti-patterns

Details in `anti-patterns.md`: `ERR-01` (4xx as a server error), `ERR-02` (business error consuming budget), `ERR-03` (logging and rethrowing), `ERR-04` (empty `catch`), `ERR-05` (retries hiding failure), `ERR-06` (GraphQL `200` with `errors[]` counted as success), `ATR-02` (open `error.type`).
