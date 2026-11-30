# Google Cloud Observability (Monitoring, Trace, Logging)

## 0. Cabeçalho

- **Verificado em:** 2026-11 (de memória do produto; a ingestão OTLP nativa via Telemetry API e o Collector do Google evoluem — confira a documentação).
- **Docs:** https://cloud.google.com/stackdriver/docs · https://cloud.google.com/stackdriver/docs/managed-prometheus

## 1. Detectar

`GOOGLE_CLOUD_PROJECT`, exporters `googlecloud`/`googlemanagedprometheus` no Collector, bibliotecas `@google-cloud/opentelemetry-*`, Ops Agent, GKE com Managed Prometheus, Terraform `google_monitoring_*`, `google_logging_*`.

## 2. Envio

- **Collector** (upstream contrib ou o "Google-Built OpenTelemetry Collector") com exporters `googlecloud` (traces, logs, métricas) e `googlemanagedprometheus` (métricas no Managed Service for Prometheus).
- **OTLP nativo** para traces/métricas via a Telemetry API (`telemetry.googleapis.com`), onde disponível — confira.
- GKE/Cloud Run: detectores de recurso (`gcp`) no Collector/SDK.

## 3. Peculiaridades do modelo de dados

- **Managed Service for Prometheus:** PromQL completo; as receitas de `prometheus-grafana.md` valem.
- **Cloud Monitoring (métricas custom):** tipos `workload.googleapis.com/...`; limites de labels por métrica e de séries.
- **Logging:** correlação com trace pelos campos `logging.googleapis.com/trace` (`projects/<id>/traces/<trace_id>`) e `logging.googleapis.com/spanId` no JSON do log — o exporter `googlecloud` faz o mapeamento; em stdout JSON, escreva esses campos.

## 4. Receitas de query

- **1–7 (métricas):** PromQL no Managed Prometheus (mesmas queries de `prometheus-grafana.md`) ou MQL/PromQL no Metrics Explorer.
- **8. Logs de um trace (Logs Explorer):**
  ```
  trace="projects/my-project/traces/4bf92f3577b34da6a3ce929d0e0e4736"
  ```
- **9. Traces por atributo:** Trace Explorer com filtros por atributo de span (`http.route:/checkout`) e status.
- **Cardinalidade:** página de uso/cotas de métricas; "Metrics Management".

## 5. SLO e alertas

- **SLOs nativos** em Cloud Monitoring (serviços → SLOs): request-based (bons/total) ou windows-based; janelas rolling (até 30 dias) ou calendário. Traduza o `slo.yaml` para request-based.
- **Alerting policies:** burn rate sobre SLO (`select_slo_burn_rate`), condições PromQL, ausência de dados; canais de notificação; documentação do alerta (markdown com runbook).
- **Como aplicar:** Terraform `google_monitoring_custom_service`, `google_monitoring_slo`, `google_monitoring_alert_policy`, `google_monitoring_notification_channel`.

## 6. Dashboards

Cloud Monitoring dashboards (JSON, Terraform `google_monitoring_dashboard`) ou Grafana com data source Managed Prometheus.

## 7. Custo e uso

Métricas: por amostras ingeridas (Managed Prometheus) ou por volume (custom metrics); Logging: por GB ingerido (com cota gratuita) e retenção além do padrão; Trace: por spans ingeridos. Use exclusões de logs (log sinks/exclusion filters) e amostragem.

## 8. Limites e armadilhas

- Logs sem os campos de trace → sem correlação na UI.
- Labels de alta cardinalidade em métricas custom → limites e custo.
- Exportar a mesma métrica pelos dois exporters (`googlecloud` e `googlemanagedprometheus`).
