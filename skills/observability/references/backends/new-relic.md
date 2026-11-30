# New Relic

## 0. Cabeçalho

- **Verificado em:** 2026-11 (de memória do produto; confira "OpenTelemetry and New Relic" na documentação).
- **Docs:** https://docs.newrelic.com/docs/opentelemetry/ · https://docs.newrelic.com/docs/service-level-management/

## 1. Detectar

`newrelic.yml`/`newrelic.js`/`newrelic.ini`, `NEW_RELIC_LICENSE_KEY`, agentes `newrelic*`, Terraform `newrelic_*`, endpoint `otlp.nr-data.net`.

## 2. Envio

- **OTLP nativo:** `https://otlp.nr-data.net` (US) / `otlp.eu01.nr-data.net` (EU), portas 4317/4318/443, header `api-key: <license key>`. Direto do SDK ou via Collector (`otlphttp`).
- **Agentes proprietários** (APM): se o projeto já usa, mantenha; não rode agente e SDK OTel instrumentando o mesmo código.

## 3. Peculiaridades do modelo de dados

- **Temporality:** prefere **delta** (`OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta`).
- Métricas viram o tipo `Metric` (consultáveis por NRQL com nome e atributos OTel); spans viram `Span`; logs `Log`.
- `service.name` define a entidade; `deployment.environment.name` e `service.version` como atributos.
- Limites de atributos (quantidade e tamanho) e de cardinalidade por métrica — confira os limites atuais.

## 4. Receitas de query (NRQL)

```sql
-- 1. Taxa de requisições por rota
SELECT rate(count(http.server.request.duration), 1 minute) FROM Metric
WHERE service.name = 'checkout' FACET http.route TIMESERIES

-- 2. Taxa de erro por error.type
SELECT filter(count(http.server.request.duration), WHERE error.type IS NOT NULL)
       / count(http.server.request.duration) * 100 AS 'erro %'
FROM Metric WHERE service.name = 'checkout' TIMESERIES

-- 3. p99
SELECT percentile(http.server.request.duration, 95, 99) FROM Metric WHERE service.name = 'checkout' TIMESERIES

-- 6. Rotas mais lentas
SELECT percentile(http.server.request.duration, 95) FROM Metric WHERE service.name = 'checkout'
FACET http.route LIMIT 10

-- 7. Cardinalidade
SELECT cardinality(http.server.request.duration) FROM Metric FACET metricName SINCE 1 day ago

-- 8. Logs de um trace
SELECT * FROM Log WHERE trace.id = '4bf92f35…'

-- 9. Traces por atributo
SELECT * FROM Span WHERE service.name = 'checkout' AND http.route = '/checkout' AND otel.status_code = 'ERROR'
```

SLI e burn rate: pelo recurso de Service Levels (seção 5). Exemplar → trace: a partir do gráfico, "View traces" no período/atributo.

## 5. SLO e alertas

- **Service Levels (SLM):** SLI definido por NRQL de eventos válidos e bons; janelas 1/7/28 dias; traduza o `slo.yaml` diretamente (28d disponível).
- **Alertas:** condições NRQL com política de notificação; alertas de burn rate sobre o SLI; "loss of signal" para ausência. Runbook URL é campo próprio da condição.
- **Como aplicar:** Terraform `newrelic_service_level`, `newrelic_nrql_alert_condition`, `newrelic_alert_policy`.

## 6. Dashboards

JSON de dashboard (export/import) ou Terraform `newrelic_one_dashboard`; widgets NRQL; variáveis de template.

## 7. Custo e uso

Cobrança principalmente por **GB ingerido** (todos os sinais) e por usuários. Consulte `NrConsumption`/`NrMTDConsumption` para o consumo por fonte. Confira a página de preços.

## 8. Limites e armadilhas

- Temporality cumulativa enviada sem configuração → interpretação incorreta de counters.
- Atributos de alta cardinalidade em métricas batem em limites de cardinalidade (dados descartados).
- Agente APM + SDK OTel no mesmo serviço → entidades e spans duplicados.
