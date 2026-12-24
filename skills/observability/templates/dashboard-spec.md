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

Each panel: **question** · **signal/metric** · **aggregation** · **attributes** · **visualization** · **unit** · **thresholds** · **what to look for** · **links**.

---

## Default service dashboard (filled in — use as is, replacing `checkout`)

### Row 1 — SLOs

| # | Panel | Metric / aggregation | Visualization | Unit | Thresholds | What to look for |
|---|---|---|---|---|---|---|
| 1 | SLI per SLO (28d) | SLI from each `slo/<journey>.yaml` | stat, one value per SLO | % | target in the name | below the target = budget exhausted |
| 2 | Remaining budget per SLO | 1 − (observed error ÷ allowed error) | gauge | % | yellow < 25%, red < 0 | follow the error budget policy |
| 3 | Burn rate 1h per SLO | error ratio ÷ (1 − target) | timeseries, one line per SLO | x | line at 14.4 | the line above is the journey that is paging |
| 4 | Burn rate 6h per SLO | same | timeseries | x | line at 6 | slow burn |

### Row 2 — Inbound: RED per endpoint (variable `$route`)

| # | Panel | Metric / aggregation | Attributes | Visualization | Unit | What to look for |
|---|---|---|---|---|---|---|
| 5 | Rate per endpoint | rate of `http.server.request.duration` (count) | method + `http.route` (top 10) | timeseries | req/s | sudden drop on all = problem before the service (LB, DNS) |
| 6 | Error rate per endpoint | with `error.type` ÷ total, **per endpoint** | method + `http.route` | timeseries | % | one endpoint alone = localized regression |
| 7 | Latency p95/p99 per endpoint | histogram percentiles | method + `http.route` | timeseries | s | p99 above the SLO threshold (line) |
| 8 | Errors by type | rate with `error.type` | `error.type` | timeseries | req/s | a new type after a deploy |
| 9 | Latency distribution | histogram buckets | — | heatmap | s | bimodal = two paths (cached/uncached) |
| 10 | Slowest endpoints | p95 over the period | method + `http.route` (top 10) | table | s | a new endpoint at the top |

### Row 3 — Outbound: one row per client in `coverage.md` (critical ones first, the others collapsed)

List **every** client and every method before drawing (`@FeignClient`, `RestClient`, `WebClient`, database, producers). For each one, the same three signals per endpoint:

| # | Panel | Metric / aggregation | Attributes | Visualization | Unit | What to look for |
|---|---|---|---|---|---|---|
| 11 | <client> — rate per endpoint | rate of `http.client.request.duration` (count) | method + `url.template` | timeseries | req/s | rise = retries; drop = open circuit breaker |
| 12 | <client> — error rate per endpoint | with `error.type` ÷ total | method + `url.template` | timeseries | % | together with inbound errors = probable cause |
| 13 | <client> — latency p95/p99 per endpoint | percentiles | method + `url.template` | timeseries | s | slow before the service becomes slow |

Database: `db.client.operation.duration` by `db.operation.name` + `db.collection.name`. Queue: `messaging.client.operation.duration` by operation + `messaging.destination.name`. An endpoint without a metric is a **gap to report**, with the instrumentation; never a panel from another source in its place.

### Row 4 — Saturation

| # | Panel | Metric | Visualization | Unit | What to look for |
|---|---|---|---|---|---|
| 14 | CPU and memory per instance | runtime/container | timeseries | %, By | memory rising without falling = leak |
| 15 | Connection pool | in use vs maximum; wait | timeseries | {connection}, s | sustained wait > 0 |
| 16 | Age of the oldest message | per queue | timeseries | s | rising = consumers are not keeping up |

### Row 5 — Links

| # | Panel | Content |
|---|---|---|
| 17 | Links | service traces (error filter), service logs, runbooks, `coverage.md`, the journey's business dashboard |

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
| 2 | Conversion | completed ÷ started | timeseries | % | drop after a deploy or flag (annotation) |
| 3 | Order value | p50/p95 of `checkout.cart.value` | timeseries | currency | sudden change in ticket size |

### Row 2: outcome by reason

| # | Panel | Metric / aggregation | Attributes | Visualization | Unit | What to look for |
|---|---|---|---|---|---|---|
| 4 | Declines by reason | rate of `checkout.payments.declined` ÷ attempts | `checkout.decline.reason` | timeseries | % | a new reason dominating = partner/rule changed |

### Row 3: technical status (optional, one row at most)

| # | Panel | Content | What to look for |
|---|---|---|---|
| 5 | Journey SLOs | green/red status of each SLO, with a link to `<service>-overview` | red: open the service dashboard. RED, latency, saturation and CPU do **not** go here |
