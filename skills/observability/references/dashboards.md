# Dashboards

Read in the `dashboard`, `plan` and `debug` modes. Goal: dashboards that answer concrete questions for a defined audience, from the overview down to the trace.

## Contents
1. One question and one audience
2. Standard service dashboard (2.1: one dashboard for every microservice)
3. Visualization rules
4. Filter variables
5. Annotations
6. Navigating to the detail
7. Business dashboards — separate from the service ones
8. Dashboard as code
9. How to apply
10. Query performance
11. Hygiene
12. Anti-patterns

## 1. One question and one audience

| Type | Question | Audience |
|---|---|---|
| **Service overview** | "is the service healthy? if not, where?" | on-call — starting point |
| **SLO** | "how much budget is left? are we burning it fast?" | team + product |
| **Component / dependency** (USE) | "is the database/queue/pool saturated?" | whoever is investigating |
| **Debug** | "what is happening on this route/version/customer?" | whoever is investigating |
| **Business** | "is the product working?" | product, business |
| **Executive** | "how are we doing this quarter?" | leadership (few numbers, trend) |

Hierarchy: **overview → component → debug**, with links between the levels. Business and executive stay **outside** this technical hierarchy, in their own dashboards connected by a link (section 7): one dashboard answers one question for one audience.

## 2. Standard service dashboard

**Mandatory and identical for every service**, generated from `coverage.md`. Whoever is on call opens any service and knows where to look. Specific dashboards are a complement, not a replacement. **Technical signals only**: business metrics go to the journey's business dashboard (section 7), and only a link to it leaves from here. From top to bottom:

1. **Health** — one strip with rate, error rate (the worst of HTTP and messages), 4xx, p99, instances, replicas missing and restarts; one table of versions, to compare a canary; one table with every SLO (target, SLI, remaining budget, burn rate) and the burn rate over time.
2. **Inbound RED** — traffic against last week; **per endpoint** (method + route), when errors and p99 started, and one table with rate, error rate, 4xx and p50/p95/p99; then **why**: one table with the failures per endpoint and cause (status, exception or `error.type`, with the p99 of the failures), and one with the 4xx per endpoint and status. No total of errors or latency of the whole service: it does not say where to look.
   **Consumers** — one table per queue or topic consumed with the same signals, next to its lag (age of the oldest message; messages only when there is no age). For a worker without HTTP, this **is** the inbound.
3. **Outbound RED per endpoint** — one table per client in `coverage.md` (each Feign client, HTTP client, database, queue) with rate, error rate and p95/p99 **for each endpoint or operation**. Critical ones first. If it does not fit in 20 panels, the row starts collapsed.
4. **Saturation** — CPU with throttling and GC; container memory with heap; one table of instances (server threads, connections, who is waiting, timeouts); one table of pods (CPU, throttling, memory, restarts, OOM); and what is specific to the service.
5. **Links** — to traces filtered by service, service logs, runbooks and the journey's business dashboard (if there is one).

**Rate, errors and latency per endpoint, inbound and outbound, are the minimum** (`DSH-08`). Before drawing, list every controller and every client method; each one appears in a panel or in the list of gaps, with the instrumentation that is missing.

**Only what belongs to the service** (`DSH-07`):

- Every query filters the service (`job`, `application`, its container, its queue). A metric that adds up the whole application is not a panel of this dashboard.
- HAProxy, ingress, gateway and mesh metrics do not replace the service's: leave a link to the proxy's dashboard.
- A panel only goes in if the metric exists: check against `/metrics` (`gen_dashboard.py --metrics`) or in Prometheus. Without access, list the queries that were not verified.
- Each panel answers the dashboard's question ("is the service healthy? if not, where?"). If you cannot say what the on-call engineer does with it, leave it out.

Deploys annotated on every chart. The ready-made neutral specification is in `templates/dashboard-spec.md`.

**Which method covers what.** Before saying a dashboard is complete, go through the table; an empty cell is a gap to report, with the metric to turn on.

| Method | Where |
|---|---|
| **RED** | inbound, consumers and outbound tables. 4xx is shown but is not an error (`errors.md`): a jump in 401/403 is a broken deploy that the error rate does not see |
| **Golden signals** | RED + saturation. Latency of failures **apart** from the others: fast failures lower the p99 and look like an improvement. In outbound they stay together: there a failure is usually a timeout |
| **USE** | table below |
| **SLO** | Health row of the service dashboard |
| **Changes** | deploy annotations, versions side by side, traffic against last week |
| **Black-box** (synthetic) and **Web Vitals** | another dashboard: `alerting.md` §12, `frontend-mobile.md` |

| Resource | Utilization | Saturation | Errors |
|---|---|---|---|
| CPU | of the limit | throttling | — |
| Memory | of the limit, heap | time in GC | OOM |
| Server threads | busy of the maximum | at the maximum, requests queue | — |
| Connection pool | in use of the maximum | waiting | timeouts |
| Volume (`blocks: [disk]`) | space and inodes | free in 3 days | — |
| Network (`blocks: [network]`) | received, sent | dropped packets | errors |
| Dependency (`blocks: [circuit_breaker]`) | — | refused calls | failed after retries |

### 2.1 One dashboard for every microservice

With several services, a dashboard that has to be created for each one does not exist for the newest one. Three levels, linked, with the same variables:

| Level | Dashboard | Question | Per service? |
|---|---|---|---|
| 1 | `microservices-overview-<convention>` | which service is unhealthy, and which endpoints fail most? | no: one table row per service, and the 20 endpoints with the most errors |
| 2 | `microservice-<convention>` | where in this service? | no: the service is the `$service` variable |
| 3 | `<service>-overview` (section 2) | SLOs, critical dependencies by name, specific panels | yes, `dashboard.yaml` |

Levels 1 and 2 come ready in `templates/shared-dashboards/`: `otel` (semconv) and `micrometer` (Spring Boot). Import `grafana/*.json`; the data source is a variable. **A new service that emits the standard metrics shows up by itself.** Level 3 is for the services that have critical journeys: SLO targets differ per service and never go in the shared one.

**Before importing**, check in the backend, on two services, the labels the YAML declares:

- `service_label` (`job`, `application`, `service_name`) and `env_label` exist in **every** metric, with the same names. A service without `env` disappears from the list: fix the tag, do not remove the filter (`DSH-02`).
- `kubernetes`: is the container named after the service? If every container is `app`, use `pod: "{service}-[a-z0-9]+-[a-z0-9]+"`. Is the namespace the environment? If not, give its name. With one namespace per service (`"{service}"`), the overview has no restarts column.
- `version_label`: exists in the metrics? Without it, remove it: the table of versions would be empty.
- Histograms are on (Micrometer: `percentiles-histogram`), otherwise there is no p99.

Then regenerate: `python scripts/gen_dashboard.py observability/dashboards/shared/<convention>.dashboard.yaml` writes both files. Rows a service may not have (consumers, database, producers, pods) show, when empty, which metric to turn on; `runtime: jvm` is the only ready-made runtime, others go in `saturation`.

**Limits:** no SLO; dependencies grouped by type and not by name; services of both conventions need the two pairs of dashboards.

## 3. Visualization rules

- **Every panel answers a question** that leads to an action (`DSH-09`). Short title; the description starts with the question and then says how to read the answer: "Why are requests failing? One cause in several endpoints = a dependency". If the answer changes nothing for whoever is reading, remove the panel.
- **Percentiles, never averages** for latency. A **heatmap** of the buckets only for one endpoint under investigation: in the whole service the bands are just different endpoints.
- **Errors as a rate** (proportion), not an absolute count.
- **Group what is read together**, not what has the same name: signals whose combination is the answer go in one panel (CPU + throttling + GC, container memory + heap). Same unit only; two units ask for a table, never a second axis.
- **Many items × several signals = one table**: a row per endpoint, pod, SLO or service, the worst first, colour on the cell and a sparkline for the trend, from zero for errors (with an automatic scale a constant 100% looks like zero). A chart per signal answers "when did it start?", so keep it only where that matters.
- **Unit on every panel** (s, ms, req/s, %, By).
- Same time range and **synchronized cursor** across panels.
- **SLO target line** on the SLI charts.
- **Red only for what is bad**; neutral blue for what is neither good nor bad (rate, instances); consistent colors for the same series in different panels.
- **Top-k** to limit series (the 10 slowest routes, not all 300).
- Reference in the same chart: last week dashed and gray, the target as a line. Legend with last and maximum.
- Counters always with `rate`/derivative — the raw value of a cumulative counter means nothing.
- Avoid pie charts (comparing angles is imprecise); use gauges sparingly (they hide the trend).
- Grafana table with sparklines: an instant query that returns a single row is taken for a time series and breaks the join. Remove its `Time` first and join by the row's key, not with `merge` (`gen_dashboard.py` does it).
- Y axis of rates starting at zero; for latency, a log scale when the tail matters.

## 4. Filter variables

- `env`, `service`, `route`, `region`, `version` — with sensible **default values** (`production`).
- **Never "All"** on a high-cardinality variable (it generates huge queries).
- **Never mix environments** in the same chart.

## 5. Annotations

Deploys (`service.version` changed), feature flag changes, incidents, maintenance. It is the fastest way to answer "what changed?".

## 6. Navigating to the detail

Metric panel → **exemplar** (point with `trace_id`) → **trace** → **logs** filtered by `trace_id`. The links use the attribute names from `attributes.md`; if the names diverge between signals, navigation breaks. Configure the correlation in the backend (data links, derived fields) — see `backends/`.

## 7. Business dashboards — separate from the service ones

**Rule: the service dashboard and the business dashboard are different dashboards**, each with its own owner, audience, folder and tags. Never put business panels in the standard service dashboard or technical panels in a business dashboard.

**Why:** each one answers one question for one audience (section 1). On-call opens the service dashboard to find the cause in seconds and needs it to be identical across all services; orders per minute or conversion there are noise and break the standardization. Product people cannot read p99 or burn rate. Mixing them also confuses the error budget: a declined payment is a technical success, and next to the error rate it looks like an incident.

**How to separate them:**

| | Service dashboard | Business dashboard |
|---|---|---|
| Question | "is the service healthy? if not, where?" | "is the product/journey working?" |
| Audience | on-call, service team | product, business, leadership |
| Scope | one service | one journey or domain (checkout, onboarding), which spans several services |
| Signals | SLOs, inbound and dependency RED, saturation (USE) | business metrics (`metrics.md` §8): orders, declines by reason, conversion, revenue, logins |
| UID / tags | `<service>-overview` · `service-overview` | `<journey>-business` · `business` |
| Folder | the service team's | the domain/product's |

**What is business:** a metric that counts or measures something in the domain (`checkout.orders.created`, `checkout.payments.declined`, `checkout.cart.value`, `auth.logins`, subscriptions, exports). **What is service:** technical semconv (`http.*`, `rpc.*`, `db.*`, `messaging.*`), runtime, container, pools, queues, Collector, and the latency/errors of an internal operation (`checkout.payment.duration` with `error.type` is technical: it measures the service, not the business). When in doubt, ask "who acts on this chart?": on-call → service; product → business.

**Correlation without mixing** — the question "does the drop in orders at 2 p.m. coincide with the rise in payment gateway errors?" can still be answered:
- **Links both ways**, keeping the time range (`keepTime`): the business dashboard points to the service dashboards of the journey; the service one points to the journey's business dashboard.
- **Same annotations** for deploys, feature flags and incidents in both: "what changed?" looks the same.
- **Same variables** (`env`, region) with the same names, so the link carries the filter along.
- If a business metric becomes a journey SLI (e.g. "orders completed ÷ started"), it goes in the service dashboard **as an SLO** (row 1, through `slo.yaml`), not as a loose panel.

**Content of the business dashboard:** volumes as a rate (`rate`) or per window (orders/h), comparison with the same time the previous week (`offset 1w`), conversion funnel, declines by limited reason, value (histogram in a currency unit), and at most one row with the **status** of the journey's SLOs (green/red, with a link to the service dashboard), never RED or saturation. Spec in `templates/dashboard-spec.md`, "Business dashboard" section.

**Generated (Grafana + Prometheus/Mimir):** fill in `templates/business-dashboard.yaml` (`kind: business`), one per journey, and run `gen_dashboard.py`. From the steps, refusals, value and segments it builds, without PromQL:

| Row | Content |
|---|---|
| Summary | total of the period, against the same period of last week, conversion of the period and of the last hour, revenue, median value, refusals |
| Volume and conversion | per hour and against last week (dashed); funnel: one row per step, share of the first and of the previous one |
| Refusals by reason | share of the attempts over time; table per reason |
| Value and segments | revenue, median and p95 of the value; one table per segment (payment method, channel) |
| Technical status | SLOs with the journey's name: OK, At risk, Exhausted; a click opens the service |

- **The flow comes first** (`business-flows.md`): the steps, the result, the owner and the target come from `business-flows.yaml`, confirmed by the user. `journey` here is the `name` of the flow. Without a target there is no colour and no line.
- **It depends on what the code emits**: unlike the service one, there is no standard metric for an order. Create the counters that are missing before generating, and check them with `--metrics`. Do not replace a missing step with an HTTP count: a 200 is not an order.
- **Few values** in `by`: reason, payment method, channel; never customer, product or free text.
- **What to tell product**: the numbers come from telemetry, so they are approximate (restarts, extrapolation) and not for accounting; the steps are counted in the same hour, not followed person by person.
- The service dashboard links back in its `links`. Technical signals are refused or warned with `DSH-06`, in both directions.

## 8. Dashboard as code

- `templates/dashboard-spec.md` describes the panels in a **neutral** way (question, signal, metric, aggregation, attributes, visualization, unit, thresholds, "what to look for").
- From the spec, generate the format of the backend in use and version it in `observability/dashboards/`.
- **Grafana:** follow the format the project already uses (JSON, Grafonnet/Jsonnet, Terraform, Foundation SDK); in a new project, **plain JSON loaded through provisioning**.
- **Grafana + Prometheus/Mimir, generated** (service; for business, section 7)**:** fill in `templates/dashboard.yaml` (service, selector, `$env`, inbound histogram, dependencies from `coverage.md`, saturation, links) and run `scripts/gen_dashboard.py`. `consumers`, `runtime: jvm`, `kubernetes` and `blocks` (disk, network, circuit breaker) are ready-made; without them the YAML asks for the PromQL. It uses the **Grafana Foundation SDK** (current schema: timeseries, stat, table — no legacy Angular panels), reads the OpenSLO SLOs for the SLO row and writes `dashboards/grafana/<uid>.json`. The YAML is the source of truth; the generated JSON is versioned too, and `--check` in CI ensures the two do not diverge. Requires Python ≥ 3.11 and `grafana-foundation-sdk~=0.0.22` (pinned version — see SKILL.md). For other backends or without the SDK, generate the format from the spec.
- Avoid generators tied to the old Grafana model (e.g. `grafana-dash-gen`: `graph`/`singlestat` panels, Graphite targets, legacy panel alerts) — Grafana 11/12 removed Angular and those alerts.
- No editing only in the UI without exporting: the next apply overwrites it or diverges.

## 9. How to apply

The same two ways as in `alerting.md`: as code through the project's pipeline (default) or `scripts/grafana_apply.py`/Grafana MCP with **dry-run and confirmation**. **Grafana:** dashboards step by step (JSON, provisioning, Terraform, API, deploy annotations) in `backends/prometheus-grafana.md`, section 6.1; applying dashboards and alerts together, in the right order, in section 6.2.

## 10. Query performance

- **Recording rules** (precomputed results) for expensive queries used in panels and alerts.
- Reasonable default ranges (6–24h); `rate` with a window compatible with the collection interval.
- Avoid regex on high-cardinality labels.

## 11. Hygiene

- Every dashboard has an **owner** and a **description** (question and audience).
- Each panel says **which question it answers and what to look for** ("if it rises above the red line, see the dependencies panel").
- At most **~15–20 panels** per dashboard; the rest goes to linked component/debug dashboards.
- Delete unused dashboards (backend access statistics) and those created for a specific incident.

## 12. Anti-patterns

Details in `anti-patterns.md`: `DSH-01` (more than 20 panels), `DSH-02` (mixed environments), `DSH-03` (panel without a unit), `DSH-04` (count without a rate), `DSH-05` (edited only in the UI), `DSH-06` (business and service in the same dashboard), `DSH-07` (panel that is not about the service), `DSH-08` (RED per endpoint missing), `DSH-09` (panel that answers no question), `MET-03` (average latency).
