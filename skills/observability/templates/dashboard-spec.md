# Dashboard: <title>

> Neutral specification (backend-independent). The skill generates the backend's format from it
> (e.g. Grafana JSON in `observability/dashboards/grafana/<uid>.json`). Reference: `references/dashboards.md`.

| | |
|---|---|
| **UID** | `<service>-overview` (fixed; alerts reference it) |
| **Question** | <"Is the service healthy? If not, where?"> |
| **Audience** | <on-call> |
| **Owner** | <team> |
| **Variables** | `env` (default `production`), `route` (top-k), `version` |
| **Annotations** | deploys (tags `deploy`, `<service>`), feature flags, incidents |

Each panel starts its description with the **question** it answers (`DSH-09`) · **signal/metric** · **aggregation** · **attributes** · **visualization** · **unit** · **thresholds** · **what to look for** · **links**.

---

## Default service dashboard (filled in — use as is, replacing `checkout`)

### Row 1 — Health

| # | Panel | Metric / aggregation | Visualization | Unit | Thresholds | What to look for |
|---|---|---|---|---|---|---|
| 1 | Now | rate, error rate (worst of HTTP and messages), 4xx, p99, instances reporting, replicas missing, restarts | stat, one strip | req/s, %, s, count | error rate 1% and 5%; p99 at the SLO threshold; 1 replica missing | the first red one says which row to read |
| — | Versions | instances, rate, error rate, 4xx, p99 per `service.version` | table, one row per version | %, s | same as "Now" | the new one worse than the old one = roll back |
| 2 | SLOs | target, SLI (28d), remaining budget, burn rate 1h and 6h from each `slo/<journey>.yaml` | table, one row per SLO | %, x | budget: orange < 25%, red < 0; burn: red at 14.4 (1h) and 6 (6h) | budget exhausted = follow the error budget policy |
| 3 | Burn rate 1h per SLO | error ratio ÷ (1 − target) | timeseries, one line per SLO | x | line at 14.4 | the line above is the journey that is paging |

### Row 2 — Inbound: RED of the service and per endpoint (variable `$route`)

| # | Panel | Metric / aggregation | Attributes | Visualization | Unit | What to look for |
|---|---|---|---|---|---|---|
| 4 | Traffic, now and last week | rate of `http.server.request.duration` (count) and the same `offset 1w` (dashed) | — | timeseries | req/s | drop against last week = problem before the service (LB, DNS) |
| 5 | Error rate per endpoint | with `error.type` ÷ total | method + `http.route` (top 10) | timeseries | % | when it started; does it match a deploy? |
| 6 | Latency p99 per endpoint | histogram percentiles, without the failures | method + `http.route` (top 10) | timeseries | s | p99 above the SLO threshold (line) |
| 7 | Endpoints | rate, error rate, 4xx, p50, p95, p99, with trends | method + `http.route` | table, worst error rate first | req/s, %, s | one endpoint alone = localized regression; only p99 high = a few slow requests, p50 too = all |
| 8 | Failure causes | failures in the period, share of all failures, trend, p99 of the failures | method + `http.route` + `error.type` (or status and exception) | table, most failures first | count, %, req/s, s | same cause in several endpoints = dependency; p99 near a round number = timeout |
| 9 | Refused requests (4xx) | requests in the period, trend; not an error | method + `http.route` + `http.response.status_code` | table | count, req/s | 401/403 = broken authentication; 400/404 = a client or contract that changed |

### Consumers: two panels per queue or topic consumed

| # | Panel | Metric / aggregation | Attributes | Visualization | Unit | What to look for |
|---|---|---|---|---|---|---|
| — | <queue> | rate, error rate, p95 and p99 of `messaging.process.duration` | consumer group + `messaging.destination.name` | table | req/s, %, s | zero with messages waiting = stuck consumer |
| — | <queue> — lag | age of the oldest message (or messages, if there is no age) | per queue | timeseries | s | rising = consumers are not keeping up |

### Row 3 — Outbound: one table per client in `coverage.md` (critical ones first)

List **every** client and every method before drawing (`@FeignClient`, `RestClient`, `WebClient`, database, producers). For each one, the same signals per endpoint:

| # | Panel | Metric / aggregation | Attributes | Visualization | Unit | What to look for |
|---|---|---|---|---|---|---|
| 10 | <client> | rate, error rate (`error.type` ÷ total), p95 and p99 of `http.client.request.duration` | method + `url.template` | table | req/s, %, s | errors or latency together with inbound = probable cause; rate rising = retries, falling = open circuit breaker |

Database: `db.client.operation.duration` by `db.operation.name` + `db.collection.name`. Queue: `messaging.client.operation.duration` by operation + `messaging.destination.name`. An endpoint without a metric is a **gap to report**, with the instrumentation; never a panel from another source in its place.

### Row 4 — Saturation

| # | Panel | Metric (worst instance) | Visualization | Unit | What to look for |
|---|---|---|---|---|---|
| 11 | CPU, throttling and garbage collection | CPU of the limit, throttled periods, share of time in GC | timeseries | % | throttling with low CPU = limit too tight; GC above 10% = latency on every endpoint |
| 12 | Memory: container and heap | working set of the limit, heap of the maximum | timeseries | % | low points of the heap rising = leak; container high with a low heap = memory outside the heap |
| 13 | Threads, connections and files per instance | server threads, connections and open files of the maximum; waiting, timeouts, blocked threads | table, one row per instance | %, count | at the maximum with low CPU = waiting for something slow; timeouts = requests that gave up |
| 14 | Pods | CPU, throttling and memory of the limit, restarts, last exit by OOM | table, one row per pod | %, count | one pod alone = that instance; all = load or leak |

### Optional: only for services that have them

| Panel | Metric | Visualization | What to look for |
|---|---|---|---|
| Volumes | space and inodes used, free, forecast for 3 days | table, one row per volume | forecast below zero = fills up before that |
| Network | received, sent, dropped packets, errors | table, one row per pod | drops = node or network, seen as timeouts in the outbound row |
| Circuit breakers and retries | open, failure rate, refused calls, success and failure after a retry | table, one row per name | success after a retry rising = degraded dependency that the error rate hides |

### Row 5 — Links

| # | Panel | Content |
|---|---|---|
| 15 | Links | service traces (error filter), service logs, runbooks, `coverage.md`, the journey's business dashboard |

---

## Specific technical panels (add below)

> Every panel filters the service; HAProxy, ingress and mesh metrics do not go here, only a link to their dashboard (`DSH-07`).
> Only the service's technical signals (queues, caches, jobs, internal calls). Business metrics (orders,
> conversion, revenue, declines, logins) do **not** go here: they go in the business dashboard below (`DSH-06`).

| # | Panel | Question | Metric / aggregation | Attributes | Visualization | Unit | Thresholds | What to look for | Links |
|---|---|---|---|---|---|---|---|---|---|
| | | | | | | | | | |

---

# Business dashboard: <journey> (separate document; do not merge with the service one)

> Copy this part to `observability/dashboards/business/<journey>.md`. A journey may depend on several
> services. This dashboard shows whether the product works, not where the service broke. Reference: `references/dashboards.md` §7.
> The steps, the owner and the target come from the confirmed flow in `business-flows.yaml` (`references/business-flows.md`).
> In Grafana with Prometheus/Mimir, `templates/business-dashboard.yaml` generates it: this table is for the other backends.

| | |
|---|---|
| **UID** | `<journey>-business` |
| **Question** | <"Is checkout selling normally?"> |
| **Audience** | <product, business> |
| **Owner** | <product/domain team> |
| **Folder / tags** | <domain> · `business`, `<journey>` |
| **Variables** | `env` (default `production`), `region`, with the same names as in the service dashboard |
| **Annotations** | the same as in the service dashboard: deploys, feature flags, incidents |
| **Links** (with `keepTime`) | service dashboards of the journey (`<service>-overview` of each one) |

### Row 1: volume and trend

| # | Panel | Metric / aggregation | Visualization | Unit | What to look for |
|---|---|---|---|---|---|
| 1 | Orders created | rate of `checkout.orders.created` vs same time 1 week ago (`offset 1w`) | timeseries | {order}/min | drop against the previous week without a drop in traffic |
| 2 | Conversion | completed ÷ started, against last week; line at the target | timeseries | % | drop after a deploy or flag (annotation) |
| — | Funnel | total per step, share of the first and of the previous one, against last week | table, one row per step | count, % | the lowest share of the previous step = where people are lost |
| 3 | Order value | p50/p95 of `checkout.cart.value` | timeseries | currency | sudden change in ticket size |

### Row 2: outcome by reason

| # | Panel | Metric / aggregation | Attributes | Visualization | Unit | What to look for |
|---|---|---|---|---|---|---|
| 4 | Declines by reason | rate of `checkout.payments.declined` ÷ attempts | `checkout.decline.reason` | timeseries | % | a new reason dominating = partner/rule changed |

### Row 3: technical status (optional, one row at most)

| # | Panel | Content | What to look for |
|---|---|---|---|
| 5 | Journey SLOs | green/red status of each SLO, with a link to `<service>-overview` | red: open the service dashboard. RED, latency, saturation and CPU do **not** go here |
