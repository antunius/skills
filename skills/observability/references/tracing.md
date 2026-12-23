# Tracing

Read in the `instrument`, `audit` and `debug` modes. Goal: complete and cheap traces — useful spans, context that does not get lost along the way and sampling that keeps what matters.

## Contents
1. Basic model
2. Span names
3. Granularity
4. Span attributes
5. Context propagation
6. Trust boundary
7. Sampling
8. Long or continuous operations
9. LLM and agents
10. Exceptions
11. Broken-trace checklist
12. Performance cost
13. Testing
14. Anti-patterns

## 1. Basic model

- **Trace** — the whole operation, identified by `trace_id`.
- **Span** — a unit of work with start, end, attributes, events and status. Spans form a parent/child tree.
- **Link** — connects a span to one in **another** trace (or to several): used for fan-in (one batch processing messages from several traces) and when you want to start a new trace without losing the origin.
- **Span event** — something point-in-time inside the span (exception, retry, cache miss) without creating a span.
- **Kinds (`SpanKind`):** `SERVER` (receives a synchronous request), `CLIENT` (makes a synchronous call), `PRODUCER` (publishes a message), `CONSUMER` (receives/processes a message), `INTERNAL` (internal work).
- **Status:** `Unset` (default), `Error` (failed, per `errors.md`), `Ok` (rarely needed — avoid setting it by hand, because it overrides decisions made by lower-level instrumentation).

## 2. Span names

Name = **what** was done, with low cardinality; the details go in attributes. Backends group and compute metrics by name.

| Bad | Good |
|---|---|
| `GET /users/42` | `GET /users/{id}` |
| `process order 123` | `order.process` (+ attribute `order.id=123`) |
| `SELECT * FROM orders WHERE id = 7` | `SELECT orders` |
| `call https://api.stripe.com/v1/charges/ch_1` | `POST /v1/charges/{id}` or `POST` |
| `handleRequest` | `checkout.payment.authorize` |
| `send to queue orders-tenant-9` | `send orders-{tenant}` |

## 3. Granularity

**Deserves a span:**
- entry and exit points (auto-instrumentation covers most of them);
- relevant business operations ("authorize payment", "calculate shipping");
- internal steps that are expensive or can fail on their own (rendering a PDF, calling the ML model).

**Does not deserve one:**
- every function or method;
- every iteration of a loop — use **span events** for milestones or **aggregate attributes** (`items.count=500`, `items.failed=3`).

Practical limit: a few dozen spans per ordinary request; hundreds indicate granularity that is too fine (cost, noise in the visualization). Spans per loop iteration blow up the trace.

## 4. Span attributes

High cardinality is welcome here: it is what lets you answer "which customers were affected?".

- Identifiers: `user.id`, `tenant.id`, `order.id`, `session.id`.
- Business context: `tenant.tier`, `checkout.payment.method`, `checkout.cart.items_count`.
- Version and flags: `service.version` (resource), `feature_flag.key` + `feature_flag.result.variant` (or the semconv feature flag format used by the version).
- The protocol attributes from `coverage.md`.

General rules on names and cardinality: `attributes.md`. Never secrets or unnecessary PII.

## 5. Context propagation

This is where traces break the most. The context has to be **extracted** on every entry and **injected** on every exit.

**Format:** W3C Trace Context (`traceparent`, `tracestate`) + W3C Baggage (`baggage`). Configure `OTEL_PROPAGATORS=tracecontext,baggage`. With legacy systems, use a composite propagator (`tracecontext,baggage,b3multi` or `xray`, `datadog`) — it extracts any of them and injects all.

**Where:**
- **HTTP:** headers. Client and server auto-instrumentation does this.
- **gRPC:** metadata.
- **Messaging:** message headers/attributes. When publishing, inject into the header; when consuming, extract.
  - Message processed individually: the `CONSUMER`/`process` span can be a **child** of the producer, or connected by a **link** (the messaging semconv recommends a link for "process" and creating its own trace when consumption is decoupled in time).
  - **Batch receive:** one span for the batch with **one link for each message**.
  - Broker without headers: put the context in an envelope inside the payload (`{"_trace": {"traceparent": "…"}, "data": …}`).
  - Details per broker: `async-and-batch.md`.
- **Inside the process:** threads, pools, executors, coroutines, callbacks, timers. The context is usually thread/task-local and does **not** cross to a new thread by itself. Each language has its own way (wrapping the executor, `context.Context`, `contextvars.copy_context`, AsyncLocalStorage) — see `languages/`.
- **Cron and jobs:** each run starts a **new trace** (there is no parent). If the job was triggered by something traced, use a link.

## 6. Trust boundary

Endpoints exposed to the public internet **start a new trace** and create a **link** to the received `traceparent`. Only the internal network is trusted to continue the trace.

Why: an external client that sends a `traceparent` with the sampling flag on can force 100% sampling (cost), inject IDs that collide with yours, or pollute traces. Many SDKs/proxies have an option for this; the edge (API gateway, ingress) is the natural place.

In the opposite direction: **never send `traceparent`/`baggage` to third parties** (external APIs, CDNs). Configure the HTTP client instrumentation to propagate only to internal domains, or remove the headers at egress.

## 7. Sampling

| Type | Where it decides | Pros | Cons |
|---|---|---|---|
| **Head** (`parentbased_traceidratio`) | at the start of the trace, in the SDK | cheap, simple | decides before knowing whether there will be an error |
| **Tail** (`tail_sampling` in the Collector) | after the complete trace, at a gateway | keeps all errors and slow traces | needs a stateful gateway and `loadbalancing` (`collector.md`) |

- **Parent-based** keeps the decision consistent: each service follows the caller's decision, so the trace is not left halfway.
- **Pitfall:** metrics derived from spans (`spanmetrics`) have to be computed **before** sampling — otherwise the request rate comes out 10× smaller.
- Logs sampled consistently with traces (same decision), so a kept trace has its logs.

**Default for a new project:**
- dev and staging: 100%;
- production **with a Collector**: 100% at the source + tail sampling at the gateway — **all errors**, **all requests above a latency threshold** (e.g. the SLO threshold), **10% of the rest**;
- production **without a Collector**: `parentbased_traceidratio` with 10% at the source, warning the user that some errors will be lost.

```
OTEL_TRACES_SAMPLER=parentbased_traceidratio
OTEL_TRACES_SAMPLER_ARG=0.1
```

## 8. Long or continuous operations

- **Jobs that take hours:** an hours-long span is hard to visualize and may be lost if the process dies before it ends. Split it into smaller spans per step/batch, each with a link to the "job" span or to the run.
- **Streaming and WebSocket:** one span **per message/command**, not one span per connection that lasts hours. The connection becomes an attribute (`connection.id`) or a short open/close span.
- **Batch:** batch span with links to the origins; item counters as attributes.

## 9. LLM and agents

- Span per model call (`CLIENT`, `gen_ai.*` attributes), per tool call and per agent step.
- Tokens and cost as attributes of the call's span.
- Prompt and response only with opt-in and redaction.
- Details in `llm.md`.

## 10. Exceptions

`record_exception` + status `Error` with a short description, per `errors.md`. Do not mark `Error` on server-side 4xx.

## 11. Broken-trace checklist

When the trace shows up cut off, with orphan spans or missing services:

1. **Different propagators** across services (one uses B3, another W3C) → standardize or use a composite propagator.
2. **Proxy, gateway or service mesh removing headers** → allow `traceparent`, `tracestate`, `baggage`.
3. **Context lost in asynchronous code** (new thread, callback, unwrapped executor) → `languages/<x>.md`.
4. **Queue without propagation** (headers not injected/extracted) → `async-and-batch.md`.
5. **Different sampling decision** across services (some sampler not parent-based) → parent-based in all of them.
6. **Service without instrumentation or with the wrong `service.name`** → the spans exist but show up as another service.
7. **Exporter failing** silently → SDK/Collector metrics for dropped spans.
8. **Clocks out of sync** → child spans appear before the parent; check NTP.
9. **Unfinished spans** (no `end()` on an error path) → never exported.

## 12. Performance cost

- **`BatchSpanProcessor` in production**, never the synchronous processor (it exports on the request thread).
- Limits per span (attributes, events, links, value size): keep the SDK defaults or adjust with `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT`, `OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT`.
- Export queue size (`OTEL_BSP_MAX_QUEUE_SIZE`): if it fills up, spans are dropped — monitor it.
- Attributes that are expensive to compute: only if the span is being recorded (`span.is_recording()`).

## 13. Testing

- **In-memory** span exporter in tests: run the operation and check name, kind, attributes, status and parent/child relationship (including across queues and threads).
- Local verification: Tempo/Jaeger through `templates/docker-compose.observability.yaml`; open the trace and confirm that it crosses all services.

## 14. Anti-patterns

Details in `anti-patterns.md`: `TRC-01` (high-cardinality span name), `TRC-02` (broken propagation), `TRC-03` (synchronous processor in production), `TRC-04` (100% without sampling), `TRC-05` (`spanmetrics` after sampling), `TRC-06` (trusting `traceparent` from the internet), `TRC-07` (sending `traceparent` to third parties), `ASY-04` (consumer not connected to the producer).
