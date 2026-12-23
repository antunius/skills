# Cost and cardinality

Read in the `plan` (estimated cost), `audit` and `instrument` modes. Goal: estimate and control the cost of telemetry before it becomes a surprise on the bill, and fix cardinality explosions.

## Contents
1. What generates cost
2. Cardinality math
3. Budget
4. Measuring current cardinality
5. Reduction techniques
6. Log volume
7. Trace volume
8. Retention
9. Estimate before adding
10. Environments
11. Governance
12. Unused metrics
13. Anti-patterns

## 1. What generates cost

| Signal | Cost unit |
|---|---|
| Metrics | **active series** (unique combinations of name + attributes) and, in some, ingested points |
| Logs | **GB ingested** and GB retained (indexing usually costs more than storage) |
| Traces | **number of spans** (or GB) ingested; large attributes increase the size |
| Profiles | continuous volume per process |

| Billing model | Examples of who uses it | What weighs most |
|---|---|---|
| Per host/container | traditional APMs | number of instances, ephemeral containers |
| Per active series / custom metric | managed metrics backends | cardinality |
| Per GB ingested | logs and many "all-in-one" backends | volume of logs and spans |
| Per event | event-oriented backends | number of spans/events |
| Self-hosted | Prometheus, Mimir, Loki, Tempo | memory, disk, operations |

Prices change often; check the vendor's page (`backends/`).

## 2. Cardinality math

Series of a metric ≈ **product of the distinct values of each attribute × instances**, and for histograms **× (buckets + 2)** (each histogram generates the buckets plus `_sum` and `_count`).

Example — `http.server.request.duration` in one service:

| Factor | Values |
|---|---|
| `http.request.method` | 5 |
| `http.route` | 30 |
| `http.response.status_code` | 8 |
| buckets + 2 | 14 + 2 = 16 |
| instances (`service.instance.id`) | 20 pods |

5 × 30 × 8 × 16 × 20 = **384,000 series** — for one metric. In practice, not every combination occurs (route X never returns 405), so the real number is usually lower; but a single unlimited attribute is enough to multiply everything: swapping `http.route` for `url.path` with 10 thousand paths generates 128 million.

**Churn:** every deploy or restart creates pods with new IDs → new series; the old ones stop receiving data but keep counting for a while (and in storage). With frequent deploys and autoscaling, the number of series "seen in the day" can be several times the number of active series. Mitigations: aggregate without `service.instance.id` where the instance does not matter (in the Collector or in recording rules), reduce buckets.

## 3. Budget

Default: **up to 1,000 series per metric** and **up to 10,000 active series per service** (summing instances). Configure it in `observability/budget.yaml` (template `templates/budget.yaml`), with justified exceptions per metric:

```yaml
defaults:
  max_series_per_metric: 1000
  max_series_per_service: 10000
exceptions:
  http.server.request.duration:
    max_series: 5000
    reason: "30 routes × 5 methods × 8 statuses × 16 buckets; aggregated without instance in the Collector"
```

`scripts/lint_metrics.py` estimates the series of the new definitions and flags overruns. Review the budget in the PR that adds metrics.

## 4. Measuring current cardinality

- **Vendor:** usage/consumption pages, usually with top metrics by series and by growth.
- **Prometheus:** TSDB status (top metrics and labels by series); series count per metric name.
- **Collector:** its own metrics of points received per pipeline.

Concrete queries per backend: `backends/<vendor>.md`.

## 5. Reduction techniques

From the cheapest to the most laborious:

1. **Remove attributes** that nobody uses or that are unlimited — View in the SDK (`metrics.md`) or `transform` in the Collector (`collector.md`).
2. **Aggregate** — drop `service.instance.id` on metrics where the instance does not matter; swap an unlimited attribute for a limited version (`tenant.tier` instead of `tenant.id`).
3. **Fewer buckets** or exponential histograms (automatic resolution at a controlled cost).
4. **Delete unused metrics** (section 12).
5. **Recording rules / pre-aggregation**, keeping only the aggregate for longer.
6. **Increase the collection interval** (15 s → 60 s) for metrics that do not need fine resolution.

## 6. Log volume

- Sampling of high-volume `INFO` (success wide events); 100% of `ERROR`.
- Level per environment; `DEBUG` off in production.
- Remove large and redundant fields (in the logger or in the Collector).
- **Tiered retention:** hot (fast search, days), cold (cheap, weeks), archive (compliance).
- Deduplicate repeated errors.
- No full payloads.

Details in `logs.md`.

## 7. Trace volume

- Sampling (`tracing.md`): tail sampling that keeps errors and slow traces.
- Spans per trace: adequate granularity (no span per loop iteration).
- Limits on attribute size and on events per span.
- Filter health checks in the Collector.

## 8. Retention

- **Per signal:** metrics for months/years (with downsampling), traces for days, logs for days/weeks.
- **Per environment:** dev and staging with short retention.
- **Compliance:** personal data kept for the minimum necessary period (`logs.md`).
- **Downsampling:** old metrics at a lower resolution (5 min, 1 h) for long-term trends.

## 9. Estimate before adding

Every `instrumentation-plan.md` has an **"Estimated cost"** section:

| New signal | Estimate | Math |
|---|---|---|
| `checkout.payment.duration` | ~1,600 series | 3 methods × 2 results × 16 buckets × ~17 pods (average) |
| wide event per request (10% of successes + errors) | ~2 GB/day | 200 req/s × 10% × 1 KB × 86,400 |
| spans from the new worker | ~5 M spans/day | 60 msg/s × 1 span per msg × 86,400 |

An order of magnitude is enough; what matters is not finding out on the bill.

## 10. Environments

- Dev and staging with more sampling (less data) and short retention, except during load tests.
- **Never send dev telemetry to the production account/tenant** — it mixes data and cost; use `deployment.environment.name` and separate credentials.

## 11. Governance

- **Cost attribution:** `service.namespace`/team attribute on every signal (`attributes.md`) to show the cost per team.
- **Cardinality explosion alert** in the standard alert set (`templates/alert-rules.yaml`), as a **ticket**: a jump in the active series of a metric or service (e.g. +50% in 1h or above the budget).
- `lint_metrics.py` in CI to block new metrics that are over budget or have forbidden attributes.

## 12. Unused metrics

**Optional** step of the `audit`, only when you have access to the backend (API or MCP): list metrics that no dashboard, alert or recording rule has queried for N days. Propose removing them or stopping collection (View/filter). Without access to the backend, skip it and record in the report that it was not checked.

## 13. Anti-patterns

Details in `anti-patterns.md`: `MET-01` (`user_id` in a label), `LOG-04` (DEBUG in production), `TRC-04` (100% of traces), `CST-01` (unused metric), `CST-02` (histogram with too many buckets), `CST-03` (dev sending to the production account), `CST-04` (no cardinality budget).
