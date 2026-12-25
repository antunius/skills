# OpenTelemetry Collector

Read in the `instrument`, `plan` and `audit` modes, and when generating `otel-collector.yaml`/`otel-collector-gateway.yaml`. The Collector is the central point between applications and backends: it enriches, protects, filters, samples and routes.

## Contents
1. Why use it (and when not to)
2. Topologies
3. Distribution and version
4. Anatomy of the configuration
5. Mandatory processors and order
6. Common receivers
7. Data protection
8. Cost control
9. Exporters and durability
10. Monitoring the Collector itself
11. Security
12. Scale and resources
13. Validating and testing
14. Anti-patterns

## 1. Why use it (and when not to)

- **Decouples application from backend:** switching or adding a vendor changes the Collector, not the code.
- **Concentrates** retries, queues, redaction, enrichment (k8s, cloud) and cost control in a single place.
- **Sends to several backends** at the same time (migration, different teams).
- Enables **tail sampling** and **metrics derived from spans**.

**When not to use it:** a small project with a backend that accepts OTLP directly; serverless where the vendor offers an extension/layer (e.g. a Lambda layer). Even in those cases, keep the SDK speaking OTLP so you can introduce the Collector later.

## 2. Topologies

| Topology | How | Good for |
|---|---|---|
| **Agent** | one Collector per host/pod (DaemonSet or sidecar) | collecting logs from files, host metrics, enriching with k8s, absorbing spikes close to the app |
| **Gateway** | central Collectors behind a load balancer | tail sampling, backend credentials in a single place, routing, central redaction |
| **Agent + gateway** | agents send to the gateway | larger environments |

**Tail sampling requires a gateway** with two tiers: the first uses the `loadbalancing` exporter with `routing_key: traceID` to send all spans of a trace to the **same** instance of the second tier, which runs `tail_sampling`.

**Default for a new project:**
- **Kubernetes:** agent as a DaemonSet; add a gateway when there is tail sampling.
- **Docker/VM:** one Collector per host.
- **Serverless:** no Collector, or the vendor's extension/layer.

## 3. Distribution and version

- **core:** basic components; **contrib:** almost everything (third-party receivers, processors such as `tail_sampling`, `k8sattributes`); **custom build with OCB** (OpenTelemetry Collector Builder): only the chosen components — smaller image, smaller attack surface.
- Start with **contrib at a pinned version** (never `latest`); recommend OCB when security or image size matter.
- Each component has a stability level (development/alpha/beta/stable). Avoid alpha in production; check the component's README for the version used.

## 4. Anatomy of the configuration

```yaml
receivers:    # how data comes in (otlp, filelog, prometheus, hostmetrics…)
processors:   # what happens in the middle (memory_limiter, batch, filter, transform…)
connectors:   # connect pipelines (spanmetrics: traces → metrics)
exporters:    # where data goes (otlp, otlphttp, prometheusremotewrite, debug…)
extensions:   # auxiliary services (health_check, file_storage, authentication)

service:
  extensions: [health_check, file_storage]
  pipelines:
    traces:  { receivers: [otlp], processors: [...], exporters: [...] }
    metrics: { receivers: [otlp, hostmetrics], processors: [...], exporters: [...] }
    logs:    { receivers: [otlp, filelog], processors: [...], exporters: [...] }
```

One pipeline per signal. A component that is declared but not in `service.pipelines` does not run. Templates commented line by line: `templates/otel-collector.yaml` (agent) and `templates/otel-collector-gateway.yaml`.

## 5. Mandatory processors and order

The order in the list is the execution order, and it matters:

1. **`memory_limiter` first** — refuses data when memory reaches the limit, before any work. Without it, a spike takes the Collector down by OOM and **everything** is lost.
2. **Enrichment** — `resourcedetection` (cloud, host), `k8sattributes` (pod, namespace, deployment). Before filtering, so you can filter by those attributes.
3. **Filter, redaction, transformation** — `filter`, `redaction`, `transform`, `attributes`. Before the batch, so no resources are spent on what will be discarded.
4. **`batch` last** before exporting — groups data for network efficiency.

```yaml
processors:
  memory_limiter:
    check_interval: 1s
    limit_percentage: 80
    spike_limit_percentage: 20
  resourcedetection:
    detectors: [env, system]          # + eks, gcp, azure… depending on the environment
  batch: {}
```

## 6. Common receivers

| Receiver | Use |
|---|---|
| `otlp` | gRPC 4317, HTTP 4318 — data from applications with the OTel SDK |
| `filelog` | logs from container stdout (the standard in `logs.md`); with `json_parser` and severity/timestamp mapping |
| `prometheus` | scraping existing `/metrics` endpoints |
| `hostmetrics` | host CPU, memory, disk, network |
| `kubeletstats`, `k8s_cluster` | metrics for pods, containers, restarts, cluster state |

## 7. Data protection

Second barrier — the first is redaction at the source (`logs.md`, `coverage.md`).

```yaml
processors:
  transform/redact_urls:
    error_mode: ignore
    trace_statements:
      - context: span
        statements:
          - replace_pattern(attributes["url.full"], "(?i)(token|access_token|api_key|key|sig|signature|password|secret|code)=[^&]*", "$$1=REDACTED")
          - delete_key(attributes, "http.request.header.authorization")
  redaction:
    allow_all_keys: true
    blocked_values:                      # regex of values to mask
      - "\\b(?:\\d[ -]*?){13,16}\\b"     # card
      - "\\b\\d{3}\\.?\\d{3}\\.?\\d{3}-?\\d{2}\\b"   # CPF
```

`$` has to be written `$$` in the Collector config. OTTL (the language of `transform`/`filter`) lets you delete, rename, hash (`SHA256`) and truncate fields.

## 8. Cost control

```yaml
processors:
  filter/healthchecks:
    error_mode: ignore
    traces:
      span:
        - 'attributes["http.route"] == "/healthz" or attributes["http.route"] == "/readyz"'
  transform/drop_high_cardinality:
    metric_statements:
      - context: datapoint
        statements:
          - delete_key(attributes, "url.path")
          - delete_key(attributes, "user.id")

connectors:
  spanmetrics:                     # RED from spans — BEFORE sampling
    histogram:
      explicit:
        buckets: [5ms, 10ms, 25ms, 50ms, 75ms, 100ms, 250ms, 500ms, 750ms, 1s, 2.5s, 5s, 7.5s, 10s]
    dimensions:
      - name: http.route
      - name: http.request.method
      - name: error.type
```

**Tail sampling** (at the gateway), with the defaults from `tracing.md`:

```yaml
processors:
  tail_sampling:
    decision_wait: 10s
    policies:
      - name: errors
        type: status_code
        status_code: { status_codes: [ERROR] }
      - name: slow
        type: latency
        latency: { threshold_ms: 800 }     # align with the SLO threshold
      - name: rest
        type: probabilistic
        probabilistic: { sampling_percentage: 10 }
```

`spanmetrics` has to receive the spans **before** `tail_sampling` (traces pipeline exporting to the connector before the sampled pipeline), otherwise the rates come out wrong.

## 9. Exporters and durability

| Exporter | Use |
|---|---|
| `otlp` / `otlphttp` | backends and gateways that accept OTLP |
| `prometheusremotewrite` | Prometheus/Mimir/Cortex/Thanos |
| `loadbalancing` | first tier of tail sampling |
| `debug` | development: prints to the Collector log |

Durability:

```yaml
extensions:
  file_storage:
    directory: /var/lib/otelcol/queue

exporters:
  otlp/backend:
    endpoint: ${env:OTLP_BACKEND_ENDPOINT}
    sending_queue:
      enabled: true
      storage: file_storage          # persistent queue: survives a restart
    retry_on_failure:
      enabled: true
```

Without a persistent queue, a Collector restart during a backend failure loses what was in memory.

## 10. Monitoring the Collector itself

The Collector exposes its own metrics (by default on `:8888`, Prometheus format; names prefixed with `otelcol_`, which vary across versions):

- data accepted and **refused** per receiver (refused = `memory_limiter` in action);
- **send failures** per exporter;
- **size and capacity of the sending queue**;
- data dropped by processors.

To find out where data is being lost, compare accepted with sent: `backends/prometheus-grafana.md` §8.1, hop 3 (valid for any backend).

`health_check` extension for liveness/readiness. **Alert when the Collector is dropping data** or its queue is close to capacity (ticket; page if it is the only path for SLO data).

## 11. Security

- **TLS** between agent and gateway and up to the backend.
- **Authentication** on exposed receivers (`bearertokenauth`, mTLS, `oidc`).
- **Never expose 4317/4318 to the internet.** For RUM, use a dedicated endpoint with CORS, a rate limit and a write-only key (`frontend-mobile.md`).
- In dev, listen on `localhost`/`127.0.0.1`, not `0.0.0.0` — recent versions already default to `localhost`; check.
- Backend credentials through an environment variable (`${env:VAR}`), never in the versioned YAML.

## 12. Scale and resources

- Size the container memory and set `memory_limiter` as a percentage of it (e.g. limit 80%, spike 20%); with Go, also set `GOMEMLIMIT` slightly below the limit.
- Agents scale with the hosts; the **gateway scales horizontally** behind a load balancer. With tail sampling, use `loadbalancing` with a DNS/k8s resolver so routing by `traceID` follows the scaling.
- Watch the gateway's CPU and queue; a growing queue = slow backend or undersized gateway.

## 13. Validating and testing

- `otelcol-contrib validate --config=…` before applying.
- `debug` exporter (with `verbosity: detailed`) to see what is passing through.
- Local stack with `templates/docker-compose.observability.yaml`.
- Config versioned in `observability/collector/`.

## 14. Anti-patterns

Details in `anti-patterns.md`: `COL-01` (no `memory_limiter` or out of order), `COL-02` (ports 4317/4318 exposed), `COL-03` (no persistent queue), `COL-04` (alpha component in production), `COL-05` (tail sampling without `loadbalancing`), `TRC-05` (`spanmetrics` after sampling).

Vendor agents (Datadog Agent etc.) and **Grafana Alloy** (an OTel-compatible alternative when the project uses the Grafana stack): `backends/`. OpenTelemetry Operator (k8s): manages Collectors and injects auto-instrumentation through CRDs — useful in large clusters; see the official documentation.
