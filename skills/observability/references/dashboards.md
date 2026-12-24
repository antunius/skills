# Dashboards

Read in the `dashboard`, `plan` and `debug` modes. Goal: dashboards that answer concrete questions for a defined audience, from the overview down to the trace.

## Contents
1. One question and one audience
2. Standard service dashboard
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

1. **SLOs** — status of each SLO, remaining budget, current burn rate (one series per journey).
2. **Inbound RED per endpoint** — rate, error rate and p95/p99 latency **for each method + route** (top-k, variable `$route`); errors by type; latency heatmap.
3. **Outbound RED per endpoint** — one row per client in `coverage.md` (each Feign client, HTTP client, database, queue) with rate, error rate and p95/p99 **for each endpoint or operation**. Critical ones first; the others in collapsed rows, which do not count towards `DSH-01`.
4. **Saturation** — CPU, memory, connection pools, threads/event loop, age of the oldest message (if there is a queue).
5. **Links** — to traces filtered by service, service logs, runbooks and the journey's business dashboard (if there is one).

**Rate, errors and latency per endpoint, inbound and outbound, are the minimum** (`DSH-08`). Before drawing, list every controller and every client method; each one appears in a panel or in the list of gaps, with the instrumentation that is missing.

**Only what belongs to the service** (`DSH-07`):

- Every query filters the service (`job`, `application`, its container, its queue). A metric that adds up the whole application is not a panel of this dashboard.
- HAProxy, ingress, gateway and mesh metrics do not replace the service's: leave a link to the proxy's dashboard.
- A panel only goes in if the metric exists: check against `/metrics` (`gen_dashboard.py --metrics`) or in Prometheus. Without access, list the queries that were not verified.
- Each panel answers the dashboard's question ("is the service healthy? if not, where?"). If you cannot say what the on-call engineer does with it, leave it out.

Deploys annotated on every chart. The ready-made neutral specification is in `templates/dashboard-spec.md`.

## 3. Visualization rules

- **Percentiles, never averages** for latency. For the full distribution, a **heatmap** of the buckets.
- **Errors as a rate** (proportion), not an absolute count.
- **Unit on every panel** (s, ms, req/s, %, By).
- Same time range and **synchronized cursor** across panels.
- **SLO target line** on the SLI charts.
- **Red only for what is bad**; consistent colors for the same series in different panels.
- **Top-k** to limit series (the 10 slowest routes, not all 300).
- Counters always with `rate`/derivative — the raw value of a cumulative counter means nothing.
- Avoid pie charts (comparing angles is imprecise); use gauges sparingly (they hide the trend).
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

**Content of the business dashboard:** volumes as a rate (`rate`) or per window (orders/h), comparison with the same time the previous week (`offset 1w`), conversion funnel, declines by limited reason, value (histogram in a currency unit), and at most one row with the **status** of the journeys' SLOs (green/red, with a link to the service dashboard), never RED or saturation. Spec in `templates/dashboard-spec.md`, "Business dashboard" section. `gen_dashboard.py` only generates the service dashboard and warns with `DSH-06` when a panel looks like business. The business dashboard is generated from the spec.

## 8. Dashboard as code

- `templates/dashboard-spec.md` describes the panels in a **neutral** way (question, signal, metric, aggregation, attributes, visualization, unit, thresholds, "what to look for").
- From the spec, generate the format of the backend in use and version it in `observability/dashboards/`.
- **Grafana:** follow the format the project already uses (JSON, Grafonnet/Jsonnet, Terraform, Foundation SDK); in a new project, **plain JSON loaded through provisioning**.
- **Grafana + Prometheus/Mimir, generated:** fill in `templates/dashboard.yaml` (service, selector, `$env`, inbound histogram, dependencies from `coverage.md`, saturation, links) and run `scripts/gen_dashboard.py`. It uses the **Grafana Foundation SDK** (current schema: timeseries, stat, gauge, heatmap, table — no legacy Angular panels), reads the OpenSLO SLOs for the SLO row and writes `dashboards/grafana/<uid>.json`. The YAML is the source of truth; the generated JSON is versioned too, and `--check` in CI ensures the two do not diverge. Requires Python ≥ 3.11 and `grafana-foundation-sdk~=0.0.22` (pinned version — see SKILL.md). For other backends or without the SDK, generate the format from the spec.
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
- Each panel says **what to look for** ("if it rises above the red line, see the dependencies panel").
- At most **~15–20 panels** per dashboard; the rest goes to linked component/debug dashboards.
- Delete unused dashboards (backend access statistics) and those created for a specific incident.

## 12. Anti-patterns

Details in `anti-patterns.md`: `DSH-01` (more than 20 panels), `DSH-02` (mixed environments), `DSH-03` (panel without a unit), `DSH-04` (count without a rate), `DSH-05` (edited only in the UI), `DSH-06` (business and service in the same dashboard), `DSH-07` (panel that is not about the service), `DSH-08` (RED per endpoint missing), `MET-03` (average latency).
