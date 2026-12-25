# AWS: CloudWatch and X-Ray

For Amazon Managed Service for Prometheus + Amazon Managed Grafana, use `prometheus-grafana.md`.

## 0. Header

- **Checked in:** 2026-11 (from product knowledge; AWS has been expanding native OTLP ingestion — check the current CloudWatch/X-Ray and ADOT documentation).
- **Docs:** https://aws-otel.github.io/ · https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Application-Monitoring-Sections.html

## 1. Detect

`aws-otel-collector`/ADOT, CloudWatch Agent (`amazon-cloudwatch-agent.json`), `aws-xray-sdk`, EMF in logs (`_aws` in the JSON), ADOT Lambda layers, Terraform `aws_cloudwatch_*`, `aws_xray_*`, Application Signals enabled.

## 2. Sending

- **ADOT** (AWS Distro for OpenTelemetry): Collector and SDKs with AWS components (`awsxray`, `awsemf` exporters, SigV4 authentication, EC2/ECS/EKS/Lambda detectors).
- **Traces:** X-Ray (`awsxray` exporter, or the X-Ray OTLP endpoint when available in the region — check).
- **Metrics:** `awsemf` (Embedded Metric Format: metrics inside structured logs) or CloudWatch Agent; managed Prometheus as an alternative.
- **Logs:** CloudWatch Logs (container driver, Fluent Bit, or exporter).
- **Lambda:** the ADOT layer/extension flushes per invocation.

## 3. Data model peculiarities

- **Metrics:** every combination of dimensions is a billed metric; maximum of 30 dimensions per metric. Choose dimensions very carefully (`attributes.md`).
- **OTel histograms → EMF:** become statistics (min/max/sum/count) or values; native percentiles only with high-resolution metrics/percentile statistics — check the `awsemf` mapping.
- **X-Ray:** its own propagation (`X-Amzn-Trace-Id`); use the composite propagator `tracecontext,baggage,xray` to cross AWS services (API Gateway, Lambda, SQS). W3C IDs are supported in current versions.
- **Application Signals:** generates RED and SLOs from spans of services instrumented with ADOT/CloudWatch Agent.

## 4. Query recipes

```sql
-- 1/2/3. CloudWatch Metrics Insights (SQL syntax)
SELECT SUM(RequestCount) FROM SCHEMA("Checkout", Service, Route) GROUP BY Route
SELECT AVG(Latency) FROM SCHEMA("Checkout", Service) WHERE Service = 'checkout'   -- percentiles: use the p95/p99 statistics in the chart
```

```
# 8. Logs of a trace (Logs Insights)
fields @timestamp, @message
| filter trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
| sort @timestamp asc

# 2. Error rate from EMF logs/wide events
stats count(*) as total, sum(error) as errors by bin(5m)
| eval error_rate = errors / total
```

- **9. Traces by attribute:** X-Ray / Transaction Search with annotation filters (`annotation.http_route = "/checkout"`), `service("checkout") { fault = true }`.
- **SLI/burn rate:** Application Signals SLOs.
- **Cardinality:** metric count per namespace in the console; costs in Cost Explorer under "CW:MetricMonitorUsage".

## 5. SLO and alerts

- **Application Signals SLOs:** on latency/availability of operations; rolling or calendar windows; burn rate alarms.
- **CloudWatch Alarms:** on metrics or Metrics Insights; **composite alarms** to reduce noise; `TreatMissingData` for absence; SNS → PagerDuty/Opsgenie (stops working on 5 April 2027)/Chatbot.
- **How to apply:** Terraform `aws_cloudwatch_metric_alarm`, `aws_cloudwatch_composite_alarm`, `aws_applicationsignals_service_level_objective` (check the resource name in your provider version), CloudFormation/CDK.

## 6. Dashboards

CloudWatch Dashboards (JSON, Terraform `aws_cloudwatch_dashboard`) or Amazon Managed Grafana with CloudWatch/X-Ray data sources.

## 7. Cost and usage

Billed by **custom metric** (each combination of dimensions), API calls, **GB of logs ingested** and stored, Logs Insights queries (GB scanned), traces recorded/retrieved. EMF logs are billed as logs + metrics. Log group retention: always set it (the default is "never expire").

## 8. Limits and pitfalls

- High-cardinality dimension in a custom metric → cost explodes.
- Log groups without retention configured.
- Broken propagation when crossing AWS services without the X-Ray propagator.
- Lambda without a flush (no layer/extension) → lost telemetry.
