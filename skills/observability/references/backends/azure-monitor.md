# Azure Monitor and Application Insights

## 0. Header

- **Checked in:** 2026-11 (from product knowledge; check "Azure Monitor OpenTelemetry Distro" in the documentation).
- **Docs:** https://learn.microsoft.com/azure/azure-monitor/app/opentelemetry-enable · https://learn.microsoft.com/azure/azure-monitor/essentials/prometheus-metrics-overview

## 1. Detect

`APPLICATIONINSIGHTS_CONNECTION_STRING`, `Microsoft.ApplicationInsights.*` packages (classic SDK), `Azure.Monitor.OpenTelemetry.*`, `@azure/monitor-opentelemetry`, `azure-monitor-opentelemetry` (Python), `applicationinsights-agent.jar` (Java), Terraform `azurerm_application_insights`, `azurerm_monitor_*`.

## 2. Sending

- **Azure Monitor OpenTelemetry Distro** per language (.NET, Java, Node, Python): OTel SDK + Application Insights exporter, configured by the connection string.
- **Collector:** `azuremonitor` exporter (contrib).
- **Azure Monitor managed service for Prometheus** + **Azure Managed Grafana**: for metrics in PromQL (see `prometheus-grafana.md`).
- **Classic Application Insights SDK:** if already in use, plan the migration to the OTel distro; do not run both.

## 3. Data model peculiarities

- `SERVER` spans → `requests` table; `CLIENT`/`INTERNAL` → `dependencies`; exceptions → `exceptions`; logs → `traces` (legacy name!); metrics → `customMetrics` (or managed Prometheus).
- `service.name` → `cloud_RoleName`; `service.instance.id` → `cloud_RoleInstance`.
- `operation_Id` = trace ID; `operation_ParentId` = parent span.
- The distro has its own sampling (by rate or rate-limited) — align it with `tracing.md`.

## 4. Query recipes (KQL, Log Analytics)

```kusto
// 1. Request rate per route
requests | where cloud_RoleName == "checkout"
| summarize count() by bin(timestamp, 5m), name

// 2. Error rate (inbound: 5xx; success = false follows the distro's rule — check)
requests | where cloud_RoleName == "checkout"
| summarize total = count(), errors = countif(toint(resultCode) >= 500) by bin(timestamp, 5m)
| extend error_rate = todouble(errors) / total

// 3/6. p95/p99 and slowest routes
requests | where cloud_RoleName == "checkout"
| summarize p95 = percentile(duration, 95), p99 = percentile(duration, 99) by name
| top 10 by p95 desc

// 8. Logs of a trace
union traces, exceptions, requests, dependencies
| where operation_Id == "4bf92f3577b34da6a3ce929d0e0e4736" | order by timestamp asc

// 9. Dependencies with errors
dependencies | where cloud_RoleName == "checkout" and success == false
| summarize count() by target, resultCode
```

Cardinality/usage: `Usage` and the workspace billing tables; for custom metrics, dimension limits. Exemplar → trace: "transaction search"/end-to-end transaction from the chart.

## 5. SLO and alerts

- There is no SLO feature as complete as in other backends: implement the SLI as a KQL query (or PromQL on managed Prometheus) and the burn rate with **log search alerts** on two windows, or use Grafana (Managed Grafana) with Sloth on managed Prometheus. Check whether there is a native SLO feature in the current version.
- **Alerts:** metric alerts, log search alerts (scheduled query rules), action groups for notification; description with the runbook.
- **How to apply:** Terraform `azurerm_monitor_scheduled_query_rules_alert_v2`, `azurerm_monitor_metric_alert`, `azurerm_monitor_action_group`; Bicep/ARM.

## 6. Dashboards

Workbooks (JSON), Azure Dashboards, or Azure Managed Grafana (recommended for those who follow `dashboards.md`).

## 7. Cost and usage

Billed by **GB ingested** into Log Analytics (with Analytics/Basic/Auxiliary plans at different costs), retention beyond what is included, custom metrics, and managed Prometheus by samples. Use the distro's sampling, filters and cheaper-plan tables for high-volume logs.

## 8. Limits and pitfalls

- Confusing the `traces` table (logs) with distributed traces.
- Classic SDK and OTel distro at the same time → duplicated telemetry.
- Distro sampling + Collector tail sampling without coordination → wrong counts.
