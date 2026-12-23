# Honeycomb

## 0. Header

- **Checked in:** 2026-11 (from product knowledge; check the "Send data with OpenTelemetry" documentation).
- **Docs:** https://docs.honeycomb.io/send-data/opentelemetry/ · https://docs.honeycomb.io/notify/alert/slos/

## 1. Detect

`HONEYCOMB_API_KEY`, `x-honeycomb-team` in the exporter config, `api.honeycomb.io` endpoint, Terraform `honeycombio_*`, Refinery (Honeycomb's tail sampling).

## 2. Sending

- **Native OTLP:** `api.honeycomb.io:443` (gRPC) or `https://api.honeycomb.io` (HTTP), header `x-honeycomb-team: <api key>` (EU: `api.eu1.honeycomb.io`).
- **Tail sampling:** Collector `tail_sampling` or **Refinery** (Honeycomb's sampling proxy), which also adjusts counts by the sample rate.
- The plain OTel SDK is the default path.

## 3. Data model peculiarities

- Model oriented to **wide events**: each span is an event with all the columns; **high cardinality is welcome** (`user.id`, `tenant.id` as columns).
- Datasets per `service.name` (environments separated by environment/API key).
- OTel metrics are supported, but the strength is querying spans: RED comes straight out of queries over spans.
- Sampling: Honeycomb uses the sample rate to reweight counts — with Refinery/the `SampleRate` attribute the counts stay correct even when sampled.

## 4. Query recipes (Query Builder)

| Question | Query |
|---|---|
| Request rate | `VISUALIZE COUNT` · `WHERE span.kind = server` · `GROUP BY http.route` |
| Error rate by `error.type` | `VISUALIZE COUNT` · `WHERE error = true` (or `error.type exists`) · `GROUP BY error.type`; ratio with a derived column |
| p95/p99 | `VISUALIZE P95(duration_ms), P99(duration_ms)` · `WHERE span.kind = server` |
| SLI | boolean derived column (e.g. `AND(LT($duration_ms, 800), NOT($error))`) used by the SLO |
| Burn rate | the SLO's burn alerts |
| Slowest routes | `VISUALIZE P95(duration_ms)` · `GROUP BY http.route` · `ORDER BY P95 desc` · `LIMIT 10` |
| Cardinality | not a cost on spans; for metrics, the usage page |
| Logs of a trace | OTel logs show up in the trace (same `trace.trace_id`) |
| Traces by attribute | `WHERE tenant.id = t_9 AND http.route = /checkout` → click a trace |
| "Why is it different?" | **BubbleUp**: compares the slow/erroring events with the baseline across all columns |

## 5. SLO and alerts

- **SLOs** based on a boolean derived column (good event = true); configurable window; translate `good`/`total` from `slo.yaml` into the column expression.
- **Burn alerts** (budget exhaustion in N hours) for page/ticket.
- **Triggers** for alerts on queries (error rate, absence with `COUNT = 0`).
- **How to apply:** Terraform `honeycombio_derived_column`, `honeycombio_slo`, `honeycombio_burn_alert`, `honeycombio_trigger`.

## 6. Dashboards

Boards with saved queries; Terraform `honeycombio_board`. Deploy annotations (markers) through the API/CLI.

## 7. Cost and usage

Billed by **events** (spans, logs) per month, not by cardinality. Control it with sampling (Refinery/tail sampling) and filters for noisy spans. Check the pricing page.

## 8. Limits and pitfalls

- Too many spans (fine granularity) is the main cost.
- Sampling without recording the sample rate → underestimated counts.
- There is a limit on columns per dataset — avoid attributes with dynamic names.
