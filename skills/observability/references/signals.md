# Signals: which one to use for each question

Read at the start of the `plan` mode and whenever you are in doubt between metric, log, trace or profile.

## Contents
1. What each signal is
2. Monitoring vs observability
3. Methods: RED, USE, Golden Signals
4. Decision table
5. Cost table
6. Correlation between signals
7. Derive instead of duplicating
8. Profiles
9. Audit logs
10. Anti-patterns

## 1. What each signal is

**Metric** — a number aggregated over time (count, sum, distribution). Cheap per event because it does not store individual events, only aggregates. It is the basis of alerts and SLOs. It does not answer "which request?" — it answers "how many, how fast, with what error rate".

**Log / event** — the record of a discrete occurrence with context (fields). Answers "what happened here, with what data". Expensive in volume; great for details that do not fit in a metric.

**Trace** — the tree of spans of an operation crossing services: shows the order, the dependencies and how much of the total time each part spent. Answers "where did the time go?" and "which service failed first?".

**Profile** — samples of where the code spends CPU, memory, locks. Answers "which function?" when the trace has already said "which service".

**Wide event** — one rich event per unit of work (request, job), with dozens of high-cardinality fields. Lets you slice by any dimension later. In practice, a well-attributed span or one canonical log line per request.

## 2. Monitoring vs observability

- **Monitoring** answers questions we already know how to ask: "did the error rate go above 1%?". It lives in metrics, dashboards and alerts.
- **Observability** lets you investigate questions nobody foresaw: "why have only plan X customers in region Y been slow since yesterday?". It requires events with rich context (traces, wide events) and the ability to slice by arbitrary attributes.

You need both: monitoring detects, observability explains.

## 3. Methods

| Method | For | Signals |
|---|---|---|
| **RED** | services (something that receives work) | **R**ate (requests/s), **E**rrors (error rate), **D**uration (latency distribution) |
| **USE** | resources (something that is consumed) | **U**tilization (% busy), **S**aturation (queue/wait), **E**rrors |
| **Golden Signals** | unified view | latency, traffic, errors, saturation |

Applications:

- **HTTP API** — RED on entry (`http.server.request.duration` with `http.route` and `error.type` gives all three at once) and RED for each outbound dependency. USE for the connection pool and the event loop/threads.
- **Queue worker** — RED of the processing per message, plus saturation: **age of the oldest message** and end-to-end latency (see `async-and-batch.md`).
- **Database** — USE: connections in use vs maximum (utilization), wait for connections/locks (saturation), errors; on the client side, RED of `db.client.operation.duration` per operation.

## 4. Decision table

| Question | Signal | Why |
|---|---|---|
| Did the error rate go up? | metric | cheap aggregate, alertable |
| Is p99 latency within the SLO? | metric (histogram) | percentiles require a distribution |
| How many orders per minute? | business metric | aggregate count |
| Why did order 123 fail? | trace + log | needs the individual case |
| Which service is the slowness in? | trace | breakdown of time across services |
| Which function consumes CPU? | profile | code resolution |
| Which customers were affected? | trace/wide event (`tenant.id`, `user.id`) | high cardinality does not fit in a metric |
| Did the nightly job run? | metric (last-success gauge) | absence needs an alert, a log does not alert |
| What changed since yesterday? | metric with deploy annotation + traces by version | compare before/after |
| Who is this SQL query slow for? | trace (database span) | context of the call |
| Is the queue piling up? | metric (age of the oldest) | saturation |
| Who accessed data X? | audit log (outside telemetry) | see section 9 |

## 5. Cost table

| Signal | Cost per event | Tolerates high cardinality? | Typical retention | Query | Good for alerting? |
|---|---|---|---|---|---|
| Metric | very low (aggregate) | **no** | months/years (with downsampling) | very fast | **yes** |
| Log | medium to high (bytes) | yes | days to weeks | medium | with caveats (prefer a metric) |
| Trace | high (spans × attributes) | yes | days | medium | indirectly (through derived metrics) |
| Profile | medium (continuous) | — | days | medium | rarely |

## 6. Correlation between signals

Isolated signals force you to investigate in three disconnected tools. Connect them:

- **Same resource attributes everywhere** — `service.name`, `service.version`, `deployment.environment.name`, `service.instance.id`. This is what lets you filter metrics, logs and traces of the same service and version.
- **`trace_id` and `span_id` in every log** emitted inside a span (through the log bridge, never by hand).
- **Exemplars** on histograms: a point in the metric references a real trace from that latency range.
- **Same attribute names** (`http.route`, `error.type`) on metrics, spans and logs — see `attributes.md`.

## 7. Derive instead of duplicating

If the spans already exist and there is no native metric, generate the RED metrics from them with the Collector's `spanmetrics` connector (see `collector.md`), instead of instrumenting the same thing twice. Beware: compute them before sampling, otherwise the rates come out wrong.

Prefer the native metric when the library already emits it (`http.server.request.duration`): it is cheaper and does not depend on the traces pipeline.

## 8. Profiles

Use when the trace has already pointed to the service and the operation but does not explain why (high CPU, GC, lock contention, allocation). Neutral tools: `pprof` (Go and others), async-profiler (JVM), py-spy (Python), Pyroscope and Parca (continuous profiling). The OTel profiles signal is still maturing — do not make it a requirement; use the native tool and, when possible, connect the profile to the span (some backends do this through span labels).

## 9. Audit logs

"Who did what, when" for compliance is not operational telemetry: it has its own retention, immutability and access control. Keep it separate from the operational log pipeline (which is sampled, redacted and discarded within days). This skill only points out that separation; it does not design the audit system.

## 10. Anti-patterns

Details and fixes in `anti-patterns.md`:
- counting events by grepping logs instead of using a counter (`LOG-05`);
- high-cardinality labels on metrics to play the role of a trace (`MET-01`);
- 100% of traces without sampling (`TRC-04`);
- the same event logged across several lines (`LOG-06`).
