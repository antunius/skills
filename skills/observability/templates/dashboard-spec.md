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
| 1 | Availability (28d) | SLI from `slo.yaml` | stat | % | red below the target | below the target = budget exhausted |
| 2 | Remaining budget | 1 − (observed error ÷ allowed error) | gauge | % | yellow < 25%, red < 0 | follow the error budget policy |
| 3 | Burn rate (1h, 6h) | error ratio ÷ (1 − target) | timeseries | x | lines at 14.4 and 6 | above the lines = page alerts |

### Row 2 — Inbound RED

| # | Panel | Metric / aggregation | Attributes | Visualization | Unit | What to look for |
|---|---|---|---|---|---|---|
| 4 | Requests | rate of `http.server.request.duration` (count) | by `http.route` (top 10) | timeseries | req/s | sudden drop = problem before the service (LB, DNS) |
| 5 | Error rate | with `error.type` ÷ total | by `error.type` | timeseries | % | a new `error.type` after a deploy |
| 6 | Latency p50/p95/p99 | histogram percentiles | total | timeseries | s | p99 above the SLO threshold (line) |
| 7 | Latency distribution | histogram buckets | — | heatmap | s | bimodal = two paths (cached/uncached) |
| 8 | Slowest routes | p95 by route | `http.route` (top 10) | table | s | a new route at the top |

### Row 3 — Outbound dependencies (one line per dependency in `coverage.md`, critical ones first)

| # | Panel | Metric / aggregation | Attributes | Visualization | Unit | What to look for |
|---|---|---|---|---|---|---|
| 9 | Errors by dependency | `http.client.request.duration`, `db.client.operation.duration`, `messaging.client.operation.duration` with `error.type` ÷ total | `server.address` / `db.system.name` / `messaging.destination.name` | timeseries | % | critical dependency with errors = probable cause |
| 10 | p95 latency by dependency | percentile | same | timeseries | s | dependency slow before the service becomes slow |

### Row 4 — Saturation

| # | Panel | Metric | Visualization | Unit | What to look for |
|---|---|---|---|---|---|
| 11 | CPU and memory per instance | runtime/container | timeseries | %, By | memory rising without falling = leak |
| 12 | Connection pool | in use vs maximum; wait | timeseries | {connection}, s | sustained wait > 0 |
| 13 | Age of the oldest message | per queue | timeseries | s | rising = consumers are not keeping up |

### Row 5 — Links

| # | Panel | Content |
|---|---|---|
| 14 | Links | service traces (error filter), service logs, runbooks, `coverage.md`, the journey's business dashboard |

---

## Specific technical panels (add below)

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
