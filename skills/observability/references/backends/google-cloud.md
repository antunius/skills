# Google Cloud Observability (Monitoring, Trace, Logging)

## 0. Header

- **Checked in:** 2026-11 (from product knowledge; native OTLP ingestion through the Telemetry API and Google's Collector evolve — check the documentation).
- **Docs:** https://cloud.google.com/stackdriver/docs · https://cloud.google.com/stackdriver/docs/managed-prometheus

## 1. Detect

`GOOGLE_CLOUD_PROJECT`, `googlecloud`/`googlemanagedprometheus` exporters in the Collector, `@google-cloud/opentelemetry-*` libraries, Ops Agent, GKE with Managed Prometheus, Terraform `google_monitoring_*`, `google_logging_*`.

## 2. Sending

- **Collector** (upstream contrib or the "Google-Built OpenTelemetry Collector") with the `googlecloud` (traces, logs, metrics) and `googlemanagedprometheus` (metrics into Managed Service for Prometheus) exporters.
- **Native OTLP** for traces/metrics through the Telemetry API (`telemetry.googleapis.com`), where available — check.
- GKE/Cloud Run: resource detectors (`gcp`) in the Collector/SDK.

## 3. Data model peculiarities

- **Managed Service for Prometheus:** full PromQL; the recipes in `prometheus-grafana.md` apply.
- **Cloud Monitoring (custom metrics):** `workload.googleapis.com/...` types; limits on labels per metric and on series.
- **Logging:** correlation with traces through the `logging.googleapis.com/trace` (`projects/<id>/traces/<trace_id>`) and `logging.googleapis.com/spanId` fields in the log JSON — the `googlecloud` exporter does the mapping; with JSON on stdout, write those fields.

## 4. Query recipes

- **1–7 (metrics):** PromQL on Managed Prometheus (same queries as in `prometheus-grafana.md`) or MQL/PromQL in the Metrics Explorer.
- **8. Logs of a trace (Logs Explorer):**
  ```
  trace="projects/my-project/traces/4bf92f3577b34da6a3ce929d0e0e4736"
  ```
- **9. Traces by attribute:** Trace Explorer with filters by span attribute (`http.route:/checkout`) and status.
- **Cardinality:** metrics usage/quota page; "Metrics Management".

## 5. SLO and alerts

- **Native SLOs** in Cloud Monitoring (services → SLOs): request-based (good/total) or windows-based; rolling windows (up to 30 days) or calendar. Translate `slo.yaml` to request-based.
- **Alerting policies:** burn rate on an SLO (`select_slo_burn_rate`), PromQL conditions, absence of data; notification channels; alert documentation (markdown with the runbook).
- **How to apply:** Terraform `google_monitoring_custom_service`, `google_monitoring_slo`, `google_monitoring_alert_policy`, `google_monitoring_notification_channel`.

## 6. Dashboards

Cloud Monitoring dashboards (JSON, Terraform `google_monitoring_dashboard`) or Grafana with the Managed Prometheus data source.

## 7. Cost and usage

Metrics: by samples ingested (Managed Prometheus) or by volume (custom metrics); Logging: by GB ingested (with a free quota) and retention beyond the default; Trace: by spans ingested. Use log exclusions (log sinks/exclusion filters) and sampling.

## 8. Limits and pitfalls

- Logs without the trace fields → no correlation in the UI.
- High-cardinality labels on custom metrics → limits and cost.
- Exporting the same metric through both exporters (`googlecloud` and `googlemanagedprometheus`).
