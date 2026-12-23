# Datadog

## 0. Header

- **Checked in:** 2026-11 (from product knowledge; OTel ingestion details change often — check the "OpenTelemetry in Datadog" documentation).
- **Docs:** https://docs.datadoghq.com/opentelemetry/ · https://docs.datadoghq.com/service_management/service_level_objectives/

## 1. Detect

`datadog.yaml`, `DD_API_KEY`/`DD_SITE`/`DD_SERVICE`/`DD_ENV`/`DD_VERSION`, `dd-trace*`/`ddtrace` libraries, Helm `datadog`, Terraform `datadog_*`, `datadogexporter` in the Collector config.

## 2. Sending

| Path | When |
|---|---|
| **OTel SDK → Datadog Agent with OTLP ingestion** (`otlp_config` in the Agent, ports 4317/4318) | Agent already installed; you want to keep OTel in the code |
| **OTel SDK → Collector with the `datadog` exporter** (contrib) or Datadog's Collector distribution (DDOT) | full OTel pipeline, several backends |
| **`dd-trace` (proprietary libraries)** | the project already uses it; specific features (profiling, ASM) |

**Coexistence:** never `dd-trace` and the OTel SDK instrumenting the same libraries (duplicated spans). `dd-trace` has an OTel API mode (the code uses the OTel API, `dd-trace` implements it) — an option for gradual migration.

**To avoid lock-in:** code with the OTel API + semconv; Datadog as the destination.

## 3. Data model peculiarities

- **Unified service tagging:** `service.name` → `service`, `deployment.environment.name` → `env`, `service.version` → `version`. Always set all three.
- **Temporality:** prefer **delta** for OTel metrics sent to Datadog.
- **Histograms:** OTel histogram → **distribution** (percentiles computed on the server, aggregatable); check the mapping mode (distributions vs counters per bucket) in the exporter.
- **Names:** OTel metrics keep the dotted name; HTTP spans become operation + resource (`http.route`).
- Logs ↔ traces correlation: `dd.trace_id`/`trace_id` in the log; Datadog accepts the OTel ID (128 bits) — check the conversion in your pipeline version.

## 4. Query recipes

| Question | Query (Datadog) |
|---|---|
| Request rate | `sum:http.server.request.duration.count{service:checkout} by {http.route}.as_rate()` (or the APM `trace.*` metrics) |
| Error rate by `error.type` | `sum:http.server.request.duration.count{service:checkout,!error.type:none} by {error.type}.as_count() / sum:http.server.request.duration.count{service:checkout}.as_count()` |
| p99 | `p99:http.server.request.duration{service:checkout}` (distribution) |
| SLI | SLO based on a metric (good/total) or on a monitor (section 5) |
| Burn rate | the SLO's native burn rate alert |
| Slowest routes | `top(p95:http.server.request.duration{service:checkout} by {http.route}, 10, 'mean', 'desc')` |
| Cardinality | **Metrics Summary** / "Usage" (custom metrics by metric and tags) |
| Logs of a trace | `trace_id:<id>` in the Log Explorer; or the Logs tab in the trace |
| Traces by attribute | Trace Explorer: `service:checkout @http.route:/checkout status:error` |
| Exemplar → trace | APM metric charts lead to the trace; for OTel metrics, use the Trace Explorer for the period |

(The exact metric names depend on the OTel → Datadog mapping configured — check in the Metrics Explorer.)

## 5. SLO and alerts

- **Native SLOs:** based on a metric (good ÷ total), on a monitor, or time-slice. Translate `slo.yaml`: `good`/`total` → numerator/denominator; 28d window → use 30d (the native windows are 7/30/90 days) and record the difference.
- **Burn rate:** the SLO's native burn rate alert (configure the long/short windows from `alerting.md`).
- **Monitors:** metric, APM, log, composite; `notify_no_data` for absence; `{{#is_alert}}` and the runbook link in the message; `team:` and `service:` tags for routing.
- **How to apply:** Terraform `datadog_service_level_objective`, `datadog_monitor`, `datadog_dashboard_json`. The direct API is not in v1 of the skill.

## 6. Dashboards

Dashboard JSON (export/import) or Terraform `datadog_dashboard_json`. Template variables `service`, `env`, `version`. Automatic deploy annotations with `version`.

## 7. Cost and usage

Billed by host/container (infra/APM), **custom metrics per unique combination of metric + tags**, indexed/ingested spans, ingested and indexed logs. **Usage** page and **Metrics without Limits** (choose which tags to index) to control cardinality. Check the pricing page.

## 8. Limits and pitfalls

- High-cardinality tags on custom metrics → the bill.
- Missing `env` → data mixed across environments.
- Two pipelines (Agent with dd-trace + OTel Collector) sending the same telemetry.
- Span retention: only the indexed ones remain searchable long term (retention filters).
