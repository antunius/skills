# Elastic (Elasticsearch, Kibana, Elastic Observability)

## 0. Cabeçalho

- **Verificado em:** 2026-11 (de memória do produto; confira "OpenTelemetry" e "EDOT" na documentação da Elastic).
- **Docs:** https://www.elastic.co/docs/solutions/observability · https://www.elastic.co/docs/reference/opentelemetry

## 1. Detectar

`elastic-apm-*` agents, `ELASTIC_APM_*`, `apm-server.yml`, Elastic Agent/Fleet, Filebeat, `@elastic/opentelemetry-node`/EDOT, Terraform `elasticstack_*`, endpoints `*.elastic-cloud.com`/`*.es.io`.

## 2. Envio

- **OTLP** para o APM Server/endpoint gerenciado (Elastic Cloud, Serverless) ou via Collector.
- **EDOT** (Elastic Distributions of OpenTelemetry): SDKs e Collector da Elastic baseados no upstream — opção quando o projeto está na Elastic.
- **Agentes Elastic APM** clássicos: se já em uso, mantenha; não duplique com SDK OTel.

## 3. Peculiaridades do modelo de dados

- Dados em data streams (`traces-*`, `metrics-*`, `logs-*`); dependendo do caminho, atributos OTel são mapeados para ECS ou armazenados em modo nativo OTel — os nomes de campo nas queries mudam. Confira no Discover qual mapeamento está em uso.
- Histogramas OTel → tipo `histogram` do Elasticsearch.
- Correlação logs ↔ traces por `trace.id`/`trace_id`.

## 4. Receitas de query

Use **ES|QL** (análise) e **KQL** (filtros na UI). Ajuste nomes de campo ao mapeamento (ECS vs OTel nativo).

```esql
// 1/2. Taxa e erro por rota (spans de servidor)
FROM traces-*
| WHERE service.name == "checkout" AND span.kind == "Server"
| STATS reqs = COUNT(*), errors = COUNT(CASE(status.code == "Error", 1, null)) BY http.route
| EVAL error_rate = errors / reqs

// 3/6. p95/p99 por rota
FROM traces-*
| WHERE service.name == "checkout"
| STATS p95 = PERCENTILE(duration, 95), p99 = PERCENTILE(duration, 99) BY http.route
| SORT p95 DESC | LIMIT 10
```

```
# 8. Logs de um trace (KQL no Discover)
trace.id : "4bf92f3577b34da6a3ce929d0e0e4736"
# 9. Traces por atributo
service.name : "checkout" and http.route : "/checkout" and event.outcome : "failure"
```

Cardinalidade/uso: Stack Management → Index Management / estatísticas de data streams. SLI, burn rate e exemplar → trace: pelos recursos de SLO e APM da UI.

## 5. SLO e alertas

- **SLOs** no Elastic Observability (indicadores por APM, KQL customizado ou métricas); janelas rolling (7/30/90 dias); burn rate alerts nativos.
- **Regras de alerta** (Kibana): threshold, log, APM, "no data"; conectores para notificação; runbook na mensagem.
- **Como aplicar:** Terraform `elasticstack_kibana_slo`, `elasticstack_kibana_alerting_rule`, `elasticstack_kibana_action_connector`.

## 6. Dashboards

Dashboards Kibana (saved objects exportáveis em NDJSON) ou Terraform; Lens/ES|QL para painéis.

## 7. Custo e uso

Self-managed: armazenamento e nós (retenção via ILM: hot/warm/cold/frozen). Cloud/Serverless: por recursos ou por GB ingerido/retido. Controle com ILM, amostragem e descarte de campos.

## 8. Limites e armadilhas

- Mistura de mapeamentos ECS e OTel nativo → queries que funcionam num índice e não em outro.
- Mapping explosion: atributos com nomes dinâmicos criam campos sem limite.
- Agentes Elastic APM + SDK OTel no mesmo serviço.
