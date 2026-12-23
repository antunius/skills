# Elastic (Elasticsearch, Kibana, Elastic Observability)

## 0. Header

- **Checked in:** 2026-11 (from product knowledge; check "OpenTelemetry" and "EDOT" in the Elastic documentation).
- **Docs:** https://www.elastic.co/docs/solutions/observability · https://www.elastic.co/docs/reference/opentelemetry

## 1. Detect

`elastic-apm-*` agents, `ELASTIC_APM_*`, `apm-server.yml`, Elastic Agent/Fleet, Filebeat, `@elastic/opentelemetry-node`/EDOT, Terraform `elasticstack_*`, endpoints `*.elastic-cloud.com`/`*.es.io`.

## 2. Sending

- **OTLP** to the APM Server/managed endpoint (Elastic Cloud, Serverless) or through the Collector.
- **EDOT** (Elastic Distributions of OpenTelemetry): Elastic's SDKs and Collector based on upstream — an option when the project is on Elastic.
- Classic **Elastic APM agents**: if already in use, keep them; do not duplicate with the OTel SDK.

## 3. Data model peculiarities

- Data in data streams (`traces-*`, `metrics-*`, `logs-*`); depending on the path, OTel attributes are mapped to ECS or stored in native OTel mode — the field names in queries change. Check in Discover which mapping is in use.
- OTel histograms → Elasticsearch `histogram` type.
- Logs ↔ traces correlation by `trace.id`/`trace_id`.

## 4. Query recipes

Use **ES|QL** (analysis) and **KQL** (UI filters). Adjust field names to the mapping (ECS vs native OTel).

```esql
// 1/2. Rate and errors per route (server spans)
FROM traces-*
| WHERE service.name == "checkout" AND span.kind == "Server"
| STATS reqs = COUNT(*), errors = COUNT(CASE(status.code == "Error", 1, null)) BY http.route
| EVAL error_rate = errors / reqs

// 3/6. p95/p99 per route
FROM traces-*
| WHERE service.name == "checkout"
| STATS p95 = PERCENTILE(duration, 95), p99 = PERCENTILE(duration, 99) BY http.route
| SORT p95 DESC | LIMIT 10
```

```
# 8. Logs of a trace (KQL in Discover)
trace.id : "4bf92f3577b34da6a3ce929d0e0e4736"
# 9. Traces by attribute
service.name : "checkout" and http.route : "/checkout" and event.outcome : "failure"
```

Cardinality/usage: Stack Management → Index Management / data stream statistics. SLI, burn rate and exemplar → trace: through the UI's SLO and APM features.

## 5. SLO and alerts

- **SLOs** in Elastic Observability (indicators from APM, custom KQL or metrics); rolling windows (7/30/90 days); native burn rate alerts.
- **Alert rules** (Kibana): threshold, log, APM, "no data"; connectors for notification; runbook in the message.
- **How to apply:** Terraform `elasticstack_kibana_slo`, `elasticstack_kibana_alerting_rule`, `elasticstack_kibana_action_connector`.

## 6. Dashboards

Kibana dashboards (saved objects exportable as NDJSON) or Terraform; Lens/ES|QL for panels.

## 7. Cost and usage

Self-managed: storage and nodes (retention through ILM: hot/warm/cold/frozen). Cloud/Serverless: by resources or by GB ingested/retained. Control it with ILM, sampling and dropping fields.

## 8. Limits and pitfalls

- Mixing ECS and native OTel mappings → queries that work on one index and not on another.
- Mapping explosion: attributes with dynamic names create unlimited fields.
- Elastic APM agents + OTel SDK in the same service.
