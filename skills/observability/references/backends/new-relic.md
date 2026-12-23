# New Relic

## 0. Header

- **Checked in:** 2026-11 (from product knowledge; check "OpenTelemetry and New Relic" in the documentation).
- **Docs:** https://docs.newrelic.com/docs/opentelemetry/ · https://docs.newrelic.com/docs/service-level-management/

## 1. Detect

`newrelic.yml`/`newrelic.js`/`newrelic.ini`, `NEW_RELIC_LICENSE_KEY`, `newrelic*` agents, Terraform `newrelic_*`, endpoint `otlp.nr-data.net`.

## 2. Sending

- **Native OTLP:** `https://otlp.nr-data.net` (US) / `otlp.eu01.nr-data.net` (EU), ports 4317/4318/443, header `api-key: <license key>`. Straight from the SDK or through the Collector (`otlphttp`).
- **Proprietary agents** (APM): if the project already uses them, keep them; do not run the agent and the OTel SDK instrumenting the same code.

## 3. Data model peculiarities

- **Temporality:** prefers **delta** (`OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta`).
- Metrics become the `Metric` type (queryable through NRQL with the OTel name and attributes); spans become `Span`; logs `Log`.
- `service.name` defines the entity; `deployment.environment.name` and `service.version` as attributes.
- Limits on attributes (count and size) and on cardinality per metric — check the current limits.

## 4. Query recipes (NRQL)

```sql
-- 1. Request rate per route
SELECT rate(count(http.server.request.duration), 1 minute) FROM Metric
WHERE service.name = 'checkout' FACET http.route TIMESERIES

-- 2. Error rate by error.type
SELECT filter(count(http.server.request.duration), WHERE error.type IS NOT NULL)
       / count(http.server.request.duration) * 100 AS 'error %'
FROM Metric WHERE service.name = 'checkout' TIMESERIES

-- 3. p99
SELECT percentile(http.server.request.duration, 95, 99) FROM Metric WHERE service.name = 'checkout' TIMESERIES

-- 6. Slowest routes
SELECT percentile(http.server.request.duration, 95) FROM Metric WHERE service.name = 'checkout'
FACET http.route LIMIT 10

-- 7. Cardinality
SELECT cardinality(http.server.request.duration) FROM Metric FACET metricName SINCE 1 day ago

-- 8. Logs of a trace
SELECT * FROM Log WHERE trace.id = '4bf92f35…'

-- 9. Traces by attribute
SELECT * FROM Span WHERE service.name = 'checkout' AND http.route = '/checkout' AND otel.status_code = 'ERROR'
```

SLI and burn rate: through the Service Levels feature (section 5). Exemplar → trace: from the chart, "View traces" for the period/attribute.

## 5. SLO and alerts

- **Service Levels (SLM):** SLI defined by NRQL for valid and good events; 1/7/28-day windows; translate `slo.yaml` directly (28d available).
- **Alerts:** NRQL conditions with a notification policy; burn rate alerts on the SLI; "loss of signal" for absence. The runbook URL is a dedicated field of the condition.
- **How to apply:** Terraform `newrelic_service_level`, `newrelic_nrql_alert_condition`, `newrelic_alert_policy`.

## 6. Dashboards

Dashboard JSON (export/import) or Terraform `newrelic_one_dashboard`; NRQL widgets; template variables.

## 7. Cost and usage

Billed mainly by **GB ingested** (all signals) and by users. Query `NrConsumption`/`NrMTDConsumption` for consumption per source. Check the pricing page.

## 8. Limits and pitfalls

- Cumulative temporality sent without configuration → counters interpreted incorrectly.
- High-cardinality attributes on metrics hit cardinality limits (dropped data).
- APM agent + OTel SDK in the same service → duplicated entities and spans.
