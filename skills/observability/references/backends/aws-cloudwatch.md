# AWS: CloudWatch e X-Ray

Para Amazon Managed Service for Prometheus + Amazon Managed Grafana, use `prometheus-grafana.md`.

## 0. Cabeçalho

- **Verificado em:** 2026-11 (de memória do produto; a AWS vem ampliando a ingestão OTLP nativa — confira a documentação atual de CloudWatch/X-Ray e ADOT).
- **Docs:** https://aws-otel.github.io/ · https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Application-Monitoring-Sections.html

## 1. Detectar

`aws-otel-collector`/ADOT, CloudWatch Agent (`amazon-cloudwatch-agent.json`), `aws-xray-sdk`, EMF em logs (`_aws` no JSON), Lambda layers ADOT, Terraform `aws_cloudwatch_*`, `aws_xray_*`, Application Signals habilitado.

## 2. Envio

- **ADOT** (AWS Distro for OpenTelemetry): Collector e SDKs com componentes AWS (exporters `awsxray`, `awsemf`, autenticação SigV4, detectores EC2/ECS/EKS/Lambda).
- **Traces:** X-Ray (exporter `awsxray`, ou o endpoint OTLP do X-Ray quando disponível na região — confira).
- **Métricas:** `awsemf` (Embedded Metric Format: métricas dentro de logs estruturados) ou CloudWatch Agent; Prometheus gerenciado como alternativa.
- **Logs:** CloudWatch Logs (driver do container, Fluent Bit, ou exporter).
- **Lambda:** layer ADOT/extension faz o flush por invocação.

## 3. Peculiaridades do modelo de dados

- **Métricas:** cada combinação de dimensões é uma métrica cobrada; máximo de dimensões por métrica (30). Escolha dimensões com muito cuidado (`attributes.md`).
- **Histogramas OTel → EMF:** viram estatísticas (min/max/sum/count) ou valores; percentis nativos só com métricas de alta resolução/estatísticas percentuais — confira o mapeamento do `awsemf`.
- **X-Ray:** propagação própria (`X-Amzn-Trace-Id`); use propagator composto `tracecontext,baggage,xray` para atravessar serviços AWS (API Gateway, Lambda, SQS). IDs W3C são suportados nas versões atuais.
- **Application Signals:** gera RED e SLOs a partir de spans de serviços instrumentados com ADOT/CloudWatch Agent.

## 4. Receitas de query

```sql
-- 1/2/3. CloudWatch Metrics Insights (sintaxe SQL)
SELECT SUM(RequestCount) FROM SCHEMA("Checkout", Service, Route) GROUP BY Route
SELECT AVG(Latency) FROM SCHEMA("Checkout", Service) WHERE Service = 'checkout'   -- percentis: use estatísticas p95/p99 no gráfico
```

```
# 8. Logs de um trace (Logs Insights)
fields @timestamp, @message
| filter trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
| sort @timestamp asc

# 2. Taxa de erro a partir de logs EMF/wide events
stats count(*) as total, sum(error) as errors by bin(5m)
| eval error_rate = errors / total
```

- **9. Traces por atributo:** X-Ray / Transaction Search com filtros por anotação (`annotation.http_route = "/checkout"`), `service("checkout") { fault = true }`.
- **SLI/burn rate:** Application Signals SLOs.
- **Cardinalidade:** contagem de métricas por namespace no console; custos no Cost Explorer por "CW:MetricMonitorUsage".

## 5. SLO e alertas

- **Application Signals SLOs:** sobre latência/disponibilidade de operações; janelas rolling ou de calendário; alarmes de burn rate.
- **CloudWatch Alarms:** sobre métricas ou Metrics Insights; **composite alarms** para reduzir ruído; `TreatMissingData` para ausência; SNS → PagerDuty/Opsgenie/Chatbot.
- **Como aplicar:** Terraform `aws_cloudwatch_metric_alarm`, `aws_cloudwatch_composite_alarm`, `aws_applicationsignals_service_level_objective` (confira o nome do recurso na versão do provider), CloudFormation/CDK.

## 6. Dashboards

CloudWatch Dashboards (JSON, Terraform `aws_cloudwatch_dashboard`) ou Amazon Managed Grafana com data sources CloudWatch/X-Ray.

## 7. Custo e uso

Cobrança por **métrica custom** (cada combinação de dimensões), chamadas de API, **GB de logs ingeridos** e armazenados, consultas Logs Insights (GB escaneados), traces registrados/recuperados. Logs EMF cobram como logs + métricas. Retenção de log groups: defina sempre (padrão é "nunca expira").

## 8. Limites e armadilhas

- Dimensão de alta cardinalidade em métrica custom → custo explode.
- Log groups sem retenção configurada.
- Propagação quebrada ao passar por serviços AWS sem o propagator X-Ray.
- Lambda sem flush (sem layer/extension) → telemetria perdida.
