# Metrics

Read in the `plan`, `instrument` and `audit` modes whenever you create, name or review metrics. Attributes (labels) are in `attributes.md`; cardinality math in `cost-and-cardinality.md`; what counts as an error in `errors.md`.

## Contents
1. Instrument types
2. Temporality
3. Histograms and buckets
4. Naming and units
5. Attributes and Views
6. Errors in the metric
7. Minimum metrics per component
8. Business metrics
9. Exemplars
10. Push vs pull
11. Project with existing metrics
12. Testing and verifying metrics
13. Anti-patterns

## 1. Instrument types

| OTel instrument | Use for | Example | Prometheus | StatsD | Datadog |
|---|---|---|---|---|---|
| **Counter** | something that only grows | orders created, bytes sent | counter | count | count |
| **UpDownCounter** | something that goes up and down, which you increment/decrement | in-flight requests, items in a local queue | gauge | gauge | gauge |
| **Histogram** | distribution of measured values | latency, payload size | histogram | timing/histogram | distribution |
| **Gauge** | instantaneous value that you set | temperature, config version | gauge | gauge | gauge |
| **Observable Counter / UpDownCounter / Gauge** | value read by a callback at collection time | memory usage, pool size, time of the last success | same | — | same |

Rules for choosing:
- If you **measure** something per event (duration, size) → Histogram.
- If you **count** events → Counter. The rate is computed in the query (`rate`), never in the application.
- If the value **already exists somewhere** (pool, queue, runtime) → Observable instrument with a callback; do not update a gauge in a loop.
- A single duration Histogram with `error.type` already gives rate, errors and latency (RED). Do not create a separate request counter and error counter on top of it.

```
# neutral pseudocode
duration = meter.create_histogram("checkout.payment.duration", unit="s",
                                  description="Time to authorize the payment")
orders   = meter.create_counter("checkout.orders.created", unit="{order}")
meter.create_observable_gauge("checkout.pool.connections.used", unit="{connection}",
                              callback=lambda: pool.in_use())
```

## 2. Temporality

- **Cumulative** — each export carries the total since the process started. This is what Prometheus expects.
- **Delta** — each export carries only what changed since the previous one. Datadog and New Relic prefer it.

Configure it in the exporter (usually `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=cumulative|delta|lowmemory`). Getting it wrong generates no error at all: the charts simply show wrong values (steps, zeros, absurd rates). Check in `backends/<vendor>.md` what the backend expects.

## 3. Histograms and buckets

**Why a histogram:** the average hides the tail. A service averaging 80 ms can have a p99 of 4 s — and the p99 is what 1 in every 100 users feels. Percentiles need the distribution.

**Never average percentiles** across instances or windows: the p99 of two pods is not the average of the p99s. Aggregate the buckets and compute the percentile afterwards.

**Avoid Summary** (percentiles computed in the application): they do not aggregate across instances and do not let you pick another percentile later.

**The bucket pitfall:** the default buckets of the OTel SDK are
`[0, 5, 10, 25, 50, 75, 100, 250, 500, 750, 1000, 2500, 5000, 7500, 10000]` — designed for **milliseconds**. With unit `s` (the semconv standard), a 300 ms (0.3) request falls in the first useful bucket and every percentile becomes "≤ 5 s". For durations in seconds, use the buckets recommended by semconv:

```
[0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10]
```

Define them through the instrument's advice (when the SDK supports it) or through a View. For long jobs, extend the tail (`30, 60, 120, 300, 600…`). Put a boundary exactly at the latency SLO threshold (see `slo.md`).

**Explicit vs exponential:** exponential (OTel) / native (Prometheus) histograms adjust the resolution by themselves and remove the need to choose buckets, with a small relative error. Use them when the backend supports them (recent Prometheus, Mimir, Datadog, New Relic, Honeycomb, Grafana Cloud); otherwise, well-chosen explicit buckets. Each explicit bucket is a series — see the cost in `cost-and-cardinality.md`.

## 4. Naming and units

- Follow semconv when a standard metric exists (`http.server.request.duration`, `db.client.operation.duration`, `messaging.process.duration`…).
- Lowercase, separated by dots, in the format `namespace.noun[.qualifier]`.
- **UCUM unit in the metadata**, not in the name: `s`, `ms`, `By`, `{request}`, `{order}`, `1` (ratio).
- Custom metrics use the **domain** as the namespace (`checkout.orders.created`), not the service name — the service is already in `service.name`.
- For Prometheus, the exporter converts: `.` → `_`, adds the unit suffix and `_total` on counters. **Do not do it by hand**, otherwise it becomes `checkout_orders_created_total_total`.

| Bad | Good | Why |
|---|---|---|
| `requestLatencyMs` | `http.server.request.duration` (unit `s`) | semconv; unit in the metadata |
| `checkout_service_orders` | `checkout.orders.created` | domain namespace; the service is a resource |
| `orders_total` (with the OTel SDK) | `checkout.orders.created` | `_total` is added by the exporter |
| `payment.duration.seconds` | `checkout.payment.duration` (unit `s`) | unit outside the name |
| `errors` | `http.server.request.duration` with `error.type` | the error is an attribute of the duration metric |
| `db_query_time` | `db.client.operation.duration` | semconv |
| `queue.size` (for lag) | `messaging.oldest_message.age` (unit `s`)* | age shows lag; size does not |
| `cache_hit_ratio` (computed in the app) | `cache.requests` with `cache.result=hit\|miss` | a ratio is computed in the query |
| `memory` | `process.memory.usage` (unit `By`) | runtime semconv |
| `active_users_by_id` | — (not a metric) | high cardinality; use span/log |

\* custom name when there is no semconv; keep the domain's standard.

## 5. Attributes and Views

Which attributes to use, names and cardinality: `attributes.md`. Here, only the **View** tool: configured in the SDK, it lets you, without touching the instrumented code,
- remove attributes from a metric (e.g. drop the `url.path` that a library added);
- change the buckets of a histogram;
- rename or drop an entire metric.

Use Views to fix third-party instrumentation. Code per language in `languages/`.

## 6. Errors in the metric

Record errors as the `error.type` attribute on the duration (or count) metric **itself**, present only when there was an error. Advantages: error rate = series with `error.type` ÷ total, in the same metric, with the same attributes — no risk of two counters diverging. What counts as an error and which values to use: `errors.md`.

## 7. Minimum metrics per component

Use the semconv names. Auto-instrumentation usually delivers the ones marked with ✓ (check in `languages/`).

| Component | Metric | Auto? |
|---|---|---|
| HTTP server | `http.server.request.duration` | ✓ |
| HTTP client | `http.client.request.duration` | ✓ |
| gRPC server/client | `rpc.server.duration` / `rpc.client.duration` | ✓ (names under review in semconv; check the version) |
| Database client | `db.client.operation.duration`, `db.client.connection.count` | ✓ in most drivers |
| Messaging | `messaging.client.operation.duration`, `messaging.process.duration`, `messaging.client.sent.messages`, `messaging.client.consumed.messages` | partial |
| Runtime | memory, GC, threads/goroutines, event loop lag (names per language) | ✓ with runtime instrumentation |
| Process/host | CPU, memory, descriptors | through the Collector (`hostmetrics`) |
| LLM | `gen_ai.client.operation.duration`, `gen_ai.client.token.usage` | partial (see `llm.md`) |

The inventory of which points the service has is in `coverage.md`.

## 8. Business metrics

These answer "is the product working?" even when the technical side says it is. Choose them by the business flows agreed with the user (`business-flows.md`) and by the decisions someone makes with them.

- **E-commerce:** `checkout.orders.created`, `checkout.payments.declined` (with a limited `checkout.decline.reason`), `checkout.cart.value` (histogram, currency unit).
- **SaaS:** `auth.logins` (with `auth.result`), `billing.subscriptions.started`, `app.exports.completed`.
- **LLM:** tokens, cost, latency per model (see `llm.md`).

**How to count a fact of the business:**

- **One counter per step**, named after the fact: `checkout.orders.created`, not `checkout.step` with a `step` label.
- **After the fact is final**: after the commit, not before it, or a rollback leaves an order that never existed. In Spring, `@TransactionalEventListener` (phase `AFTER_COMMIT`) or a `TransactionSynchronization`; in Django, `transaction.on_commit`.
- **Once per fact**: a retry or a redelivered message must not count again. Count where the change of state happens, not where the request arrives.
- **Starting at zero**: create the series when the process starts, with the known values of each label. A counter that is born at 1 hides its first event from `increase()` (`critical-journeys.md` §2).
- **Reasons in a closed list**, with `other` for the rest; the provider's text goes in the log.

Business errors (payment declined, validation) live here, not in `error.type` — they do not consume error budget (see `errors.md`).

## 9. Exemplars

An exemplar is a point in the metric that carries the `trace_id` of a real measurement. On the dashboard, clicking a latency spike takes you to the trace of that request. Enable it when the backend supports it (Prometheus/Grafana/Mimir/Tempo, Datadog, Honeycomb…). In the OTel SDK, exemplars are collected by default when there is an active span and the sampler sampled it (`OTEL_METRICS_EXEMPLAR_FILTER=trace_based`). For Prometheus, the scrape has to use the OpenMetrics format.

## 10. Push vs pull

- **Pull (Prometheus scrape)** — the application exposes `/metrics`; the server collects. Simple, discovers targets through k8s.
- **Push (OTLP)** — the application sends to the Collector/backend. Default with the OTel SDK.
- **Short-lived jobs** (cron, batch, serverless) die before the next scrape: use OTLP push with `forceFlush`/`shutdown` at the end. Pushgateway only with caveats: it keeps the last value forever (old data looks current) and becomes a single point of failure.

## 11. Project with existing metrics

- Keep the existing standard (e.g. the Prometheus client's `http_requests_total`). Consistency within the project is worth more than semconv **when creating a new metric**.
- Keeping is not approving: in an `audit`, every name or tag outside the convention of the client in use is a finding, even if it is old and the whole project does the same. Record it with the correct name and the migration plan; do not rename it.
- Never rename without a **migration plan**: emit both for a period, migrate dashboards and alerts, remove the old one.
- New metrics follow semconv only if the project already uses the OTel SDK; otherwise, follow the convention of the client in use.

## 12. Testing and verifying metrics

"I created the metric — how do I know it is coming out right?" Follow the six steps in order; each one catches a type of failure the previous one does not see. The commands for each stack are in `languages/<language>.md`, "Verify locally" section.

| # | Question | How to verify | Typical failure |
|---|---|---|---|
| 1 | **Does it exist?** | console exporter, `/metrics` endpoint (or `/actuator/prometheus`), or the local stack | instrument created but SDK/registry not configured; metric created only inside the handler (it only appears after the 1st call) |
| 2 | **Right name, type and unit?** | the `# TYPE` line and the final exported name (`checkout_orders_created_total`, `..._seconds_bucket`) | `_total_total` (`MET-05`); counter became a gauge; unit in ms (`MET-09`) |
| 3 | **Complete distribution?** | histogram with `_bucket{le=…}` series and a boundary at the SLO threshold | only `_count`/`_sum`/`_max` (`MET-10`); buckets in ms with unit `s` (`MET-02`) |
| 4 | **Expected tags and values?** | labels of each series; values within the catalog list (`attributes.yaml`) | ID, path or e-mail in a label (`MET-01`, `ATR-01`); different keys under the same name (`MET-11`); a required tag missing (`ATR-05`) — `lint_metrics.py --exposition <url>` |
| 5 | **Does the value move when exercised?** | call the endpoint/job and watch the value change (counter goes up by 1, histogram gains 1 in `_count`) | increment on the wrong path (only on success, never on error); `error.type` missing when it fails |
| 6 | **Does it reach the backend, within budget?** | `up{job=…}` and `rate(<metric>[5m])` in Prometheus/Grafana; series count | target not being scraped; wrong temporality (`MET-07`); series above the budget (`cost-and-cardinality.md`) |

Automate what you can:
- **Unit test** with an in-memory reader/registry: run the operation, collect and check name, unit, attributes and value — including on the error path (code in `languages/`).
- **`scripts/lint_metrics.py`** on the definitions (`observability/metrics.yaml`) and `--scan src/` on the code: catches names outside the convention, units, inconsistent buckets, Timer without a histogram, tags outside the convention or the catalog, high-cardinality labels, inconsistent tags and budget overruns. `--inventory` lists every metric with its tags and verdict; `UNRESOLVED` marks what the scan could not read and you must check by hand.
- In the response, show the real output of the steps you ran (the metric's line in `/metrics`, the query) and say which ones you did **not** run.

## 13. Anti-patterns

Details in `anti-patterns.md`: `MET-01` (high cardinality), `MET-02` (buckets in ms with unit `s`), `MET-03` (average latency), `MET-04` (Summary), `MET-05` (`_total`/unit by hand with the OTel SDK), `MET-06` (renaming without migration), `MET-07` (wrong temporality), `MET-08` (Prometheus counter without `_total`), `MET-09` (non-base unit with a Prometheus client), `MET-10` (Micrometer Timer without a histogram), `MET-11` (same metric with different tags), `CST-02` (histogram with too many buckets).
