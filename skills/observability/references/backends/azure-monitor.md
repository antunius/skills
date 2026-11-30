# Azure Monitor e Application Insights

## 0. Cabeçalho

- **Verificado em:** 2026-11 (de memória do produto; confira "Azure Monitor OpenTelemetry Distro" na documentação).
- **Docs:** https://learn.microsoft.com/azure/azure-monitor/app/opentelemetry-enable · https://learn.microsoft.com/azure/azure-monitor/essentials/prometheus-metrics-overview

## 1. Detectar

`APPLICATIONINSIGHTS_CONNECTION_STRING`, pacotes `Microsoft.ApplicationInsights.*` (SDK clássico), `Azure.Monitor.OpenTelemetry.*`, `@azure/monitor-opentelemetry`, `azure-monitor-opentelemetry` (Python), `applicationinsights-agent.jar` (Java), Terraform `azurerm_application_insights`, `azurerm_monitor_*`.

## 2. Envio

- **Azure Monitor OpenTelemetry Distro** por linguagem (.NET, Java, Node, Python): SDK OTel + exporter para Application Insights, configurado pela connection string.
- **Collector:** exporter `azuremonitor` (contrib).
- **Azure Monitor managed service for Prometheus** + **Azure Managed Grafana**: para métricas em PromQL (ver `prometheus-grafana.md`).
- **SDK clássico do Application Insights:** se já em uso, planeje a migração para a distro OTel; não rode os dois.

## 3. Peculiaridades do modelo de dados

- Spans `SERVER` → tabela `requests`; `CLIENT`/`INTERNAL` → `dependencies`; exceções → `exceptions`; logs → `traces` (nome legado!); métricas → `customMetrics` (ou Prometheus gerenciado).
- `service.name` → `cloud_RoleName`; `service.instance.id` → `cloud_RoleInstance`.
- `operation_Id` = trace ID; `operation_ParentId` = span pai.
- Amostragem própria da distro (por taxa ou rate-limited) — alinhe com `tracing.md`.

## 4. Receitas de query (KQL, Log Analytics)

```kusto
// 1. Taxa de requisições por rota
requests | where cloud_RoleName == "checkout"
| summarize count() by bin(timestamp, 5m), name

// 2. Taxa de erro (inbound: 5xx; success = false segue a regra da distro — confira)
requests | where cloud_RoleName == "checkout"
| summarize total = count(), errors = countif(toint(resultCode) >= 500) by bin(timestamp, 5m)
| extend error_rate = todouble(errors) / total

// 3/6. p95/p99 e rotas mais lentas
requests | where cloud_RoleName == "checkout"
| summarize p95 = percentile(duration, 95), p99 = percentile(duration, 99) by name
| top 10 by p95 desc

// 8. Logs de um trace
union traces, exceptions, requests, dependencies
| where operation_Id == "4bf92f3577b34da6a3ce929d0e0e4736" | order by timestamp asc

// 9. Dependências com erro
dependencies | where cloud_RoleName == "checkout" and success == false
| summarize count() by target, resultCode
```

Cardinalidade/uso: `Usage` e tabelas de faturamento do workspace; para métricas custom, limites de dimensões. Exemplar → trace: "transaction search"/end-to-end transaction a partir do gráfico.

## 5. SLO e alertas

- Não há um recurso de SLO tão completo quanto em outros backends: implemente o SLI como query KQL (ou PromQL no Prometheus gerenciado) e burn rate com **log search alerts** em duas janelas, ou use Grafana (Managed Grafana) com Sloth sobre o Prometheus gerenciado. Confira se há recurso nativo de SLO na versão atual.
- **Alertas:** metric alerts, log search alerts (scheduled query rules), action groups para notificação; descrição com runbook.
- **Como aplicar:** Terraform `azurerm_monitor_scheduled_query_rules_alert_v2`, `azurerm_monitor_metric_alert`, `azurerm_monitor_action_group`; Bicep/ARM.

## 6. Dashboards

Workbooks (JSON), Azure Dashboards, ou Azure Managed Grafana (recomendado para quem segue `dashboards.md`).

## 7. Custo e uso

Cobrança por **GB ingerido** no Log Analytics (com planos Analytics/Basic/Auxiliary de custo diferente), retenção além da inclusa, métricas custom e Prometheus gerenciado por amostras. Use amostragem da distro, filtros e tabelas de plano mais barato para logs de alto volume.

## 8. Limites e armadilhas

- Confundir a tabela `traces` (logs) com traces distribuídos.
- SDK clássico e distro OTel ao mesmo tempo → telemetria duplicada.
- Amostragem da distro + tail sampling no Collector sem coordenação → contagens erradas.
