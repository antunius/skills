# Instrumenting without changing the code

Read in `plan` and `instrument` when the code cannot be changed or rebuilt (closed binary, legacy, third-party image), or when many services on Kubernetes need basic telemetry at once.

- **Checked in:** 2026-12, against opentelemetry.io. OBI v1.0.1 was run in Docker with the capabilities of §2 and the configuration of §3; the Kubernetes manifests were not run on a cluster.
- **Docs:** https://opentelemetry.io/docs/zero-code/obi/ · https://opentelemetry.io/docs/platforms/kubernetes/operator/automatic/ · https://grafana.com/docs/beyla/latest/

## Contents
1. Which way
2. eBPF: requirements and privileges
3. eBPF on Kubernetes
4. OpenTelemetry Operator
5. What stays uncovered
6. It does not show up

## 1. Which way

Take the first row that applies:

| Situation | Way | Why |
|---|---|---|
| the code can be changed and rebuilt | language agent or SDK (`languages/<x>.md`) | the only way to business metrics and your own spans |
| Java, Python, Node or .NET, you control the start command | the language agent, through environment variables | no new component in the cluster |
| many such services on Kubernetes | OpenTelemetry Operator (§4) | one annotation per service instead of one image change per service |
| closed or legacy binary, or a language without an agent (Go, Rust, C++) that cannot be rebuilt | eBPF (§2, §3) | reads the traffic from the kernel; does not touch the process |
| not Linux, or serverless/managed nodes without privileged access | metrics from the proxy, as an identified complement (`alerting.md` §5.1) | neither way above works there |

**OBI or Beyla:** OBI (OpenTelemetry eBPF Instrumentation) is the project Grafana donated to OpenTelemetry; Beyla is Grafana's distribution of it. Default: OBI. Keep Beyla where it is already installed.

**One source per service.** SDK and eBPF on the same service count every request twice. OBI skips services that already export OTLP, but custom `rules` replace that built-in exclusion: keep it in the list, as in §3.

## 2. eBPF: requirements and privileges

- Linux 5.8+ (RHEL family: 4.18+ with backports), with BTF: `ls /sys/kernel/btf/vmlinux`. `amd64` or `arm64`.
- It sees the processes of the **whole node** (`hostPID: true`). This is a security decision: show the manifest and get a yes from whoever owns the cluster before applying.
- **Capabilities, not `privileged: true`.** Start with the list in §3 and add only what a feature needs:

| Feature | Also needs |
|---|---|
| HTTP/gRPC/SQL metrics and spans | nothing |
| trace context between services (off by default) | `NET_ADMIN`, `hostNetwork: true`, `/sys/fs/cgroup` mounted, `capture.engine.propagation.context_propagation: all` |
| trace context inside Go libraries; `trace_id` in the logs | `SYS_ADMIN`, almost the same as privileged |

- Without context propagation, each service has its own separate trace. Over HTTPS it only works between services that OBI instruments, and an L7 proxy in between breaks it.
- Pin the image to a release. `main` and `latest` change without notice.

## 3. eBPF on Kubernetes

A DaemonSet, limited to the services you name. Try one service on one node before the rest.

```yaml
apiVersion: v1
kind: ServiceAccount
metadata: { name: obi, namespace: observability }
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: { name: obi }
rules:
  - { apiGroups: ["apps"], resources: ["replicasets"], verbs: ["list", "watch"] }
  - { apiGroups: [""], resources: ["pods", "services", "nodes"], verbs: ["list", "watch"] }
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: { name: obi }
subjects: [{ kind: ServiceAccount, name: obi, namespace: observability }]
roleRef: { apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: obi }
---
apiVersion: v1
kind: ConfigMap
metadata: { name: obi-config, namespace: observability }
data:
  obi.yaml: |
    file_format: "1.0"                 # version of the schema, not of OBI
    tracer_provider:
      processors:
        - batch:
            exporter:
              otlp_grpc: { endpoint: "http://otel-collector:4317", tls: { insecure: true } }
    meter_provider:
      readers:
        - periodic:
            interval: 60000
            exporter:
              otlp_grpc: { endpoint: "http://otel-collector:4317", tls: { insecure: true } }
    extensions:
      obi:
        version: "2.0"
        capture:
          policy: { default_action: exclude }        # only what is listed below
          rules:
            - action: exclude                        # already has an SDK: do not count twice
              match: { process: { exports_otlp: { port: 4317, protocol: protobuf } } }
            - action: include
              match:
                kubernetes: { namespace_glob: ["billing"] }
                process: { open_ports: "8080" }
          instrumentation:
            http:
              enabled: { traces: true, metrics: true }
              routes:
                incoming:
                  patterns: ["/invoices/{id}"]       # the routes you know
                  ignored_patterns: ["/healthz"]
                  unmatched: low-cardinality         # never "path": one series per URL
        enrich:
          enrichers:
            kubernetes: { mode: enabled }
---
apiVersion: apps/v1
kind: DaemonSet
metadata: { name: obi, namespace: observability }
spec:
  selector: { matchLabels: { app: obi } }
  template:
    metadata: { labels: { app: obi } }
    spec:
      serviceAccountName: obi
      hostPID: true
      containers:
        - name: obi
          image: otel/ebpf-instrument:v1.0.1
          env: [{ name: OTEL_EBPF_CONFIG_PATH, value: /config/obi.yaml }]
          securityContext:
            runAsUser: 0
            readOnlyRootFilesystem: true
            capabilities:
              drop: [ALL]
              add: [BPF, PERFMON, SYS_PTRACE, NET_RAW, CHECKPOINT_RESTORE, DAC_READ_SEARCH]
          volumeMounts:
            - { name: config, mountPath: /config }
            - { name: run, mountPath: /var/run/obi }
            - { name: tracefs, mountPath: /sys/kernel/tracing }
      volumes:
        - { name: config, configMap: { name: obi-config } }
        - { name: run, emptyDir: {} }
        - { name: tracefs, hostPath: { path: /sys/kernel/tracing, type: Directory } }
```

- **Validate before applying:** `docker run --rm -v "$PWD:/c" otel/ebpf-instrument:v1.0.1 config validate /c/obi.yaml`. Many examples on the internet use the old configuration (`discovery:`, `BEYLA_*`); `config migrate <file>` converts it.
- **`routes` is the cardinality control.** A service whose routes you do not know: start with `low-cardinality` alone, look at the `http_route` values that arrive, then write the patterns.
- **What comes out:** `http.server.request.duration`, `http.client.request.duration`, `rpc.*.call.duration` and `db.client.operation.duration`, with semconv names. The dashboards, SLOs and alerts of this skill work on them. On the server side only a 5xx gets `error_type`, as in `errors.md`.
- **`service.name`** comes from the labels `app.kubernetes.io/name` and similar, or else from the workload or the executable (`nginx`). `deployment.environment.name` does not come: add it in the Collector (`resource` processor).
- Name the languages and protocols of the service against the [support list](https://opentelemetry.io/docs/zero-code/obi/configure/export-data/) before promising anything.

## 4. OpenTelemetry Operator

Injects the language agent when the pod is created. No image change, but the pod restarts.

```yaml
apiVersion: opentelemetry.io/v1alpha1
kind: Instrumentation
metadata: { name: default, namespace: shop }
spec:
  exporter: { endpoint: http://otel-collector.observability.svc.cluster.local:4318 }
  propagators: [tracecontext, baggage]
  sampler: { type: parentbased_traceidratio, argument: "1" }   # sample at the Collector (tracing.md)
  nodejs:
    env:                                                       # Node speaks gRPC by default
      - { name: OTEL_EXPORTER_OTLP_ENDPOINT, value: "http://otel-collector.observability.svc.cluster.local:4317" }
```

```yaml
# Deployment: in the pod template, not in the metadata of the Deployment
spec:
  template:
    metadata:
      annotations:
        instrumentation.opentelemetry.io/inject-java: "true"   # or -python, -nodejs, -dotnet
        resource.opentelemetry.io/service.name: checkout
```

- **Order:** cert-manager (or the Helm option for a self-signed certificate) → Operator → `Instrumentation` → pods. A pod created before the `Instrumentation` gets nothing: `kubectl rollout restart`.
- **Port per language:** Java, Python, .NET and Go use HTTP (4318); Node uses gRPC (4317). Python does not support gRPC here. Without `endpoint`, the default is `localhost:4317`, which goes nowhere.
- **Alpine images:** Python and .NET need the musl annotation (`otel-python-platform: "musl"`, `otel-dotnet-auto-runtime: "linux-musl-x64"`, same prefix).
- **Python logs** are not exported unless `OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true`.
- **Go** is eBPF in a **privileged** sidecar, needs `otel-go-auto-target-exe` with the path of the binary, and is off by default (`enable-go-instrumentation`). Prefer §3.
- **`service.name` and `service.version`** come from the workload name and the image tag. Set the annotations when those are not good names.
- One service and one environment at a time: the agent changes startup time and memory.

## 5. What stays uncovered

Say this in the delivery and mark it in `coverage.md`. It is a floor, not the finished work:

| | Operator (agent) | eBPF |
|---|---|---|
| Rate, errors and latency per route | yes | yes, with the routes configured |
| Databases, queues, outbound calls | what the agent supports | supported protocols; an encrypted or proprietary one is not seen |
| Business metrics (orders, refusals, value) | no | no |
| Your own spans and attributes | no | no |
| Business error returned with 200 | no | no |
| `trace_id` in the logs | depends on the language | opt-in, off by default |

**`trace_id` in the logs through eBPF** (`correlation.log_trace_annotation`, with `match`) needs kernel 6.0+, `/sys/fs/bpf` mounted and `SYS_ADMIN`, and only reaches a line written by the thread handling the request, during the span. Runtimes that buffer the output lose it. In the test for this skill it did not reach nginx access logs. Do not promise it: enable it and look at a line.

A critical journey that depends on something in a "no" row still has no alert for it. Say so, and which code change solves it.

## 6. It does not show up

**eBPF:**

1. `kubectl logs ds/obi`: is there an `instrumenting process` line with your executable? If not, the rule does not match (port, namespace) or the service already exports OTLP.
2. In the same log, look for `Required system capabilities not present` and `not supported`. OBI keeps running without what is missing; `capture.safety.enforce_system_capabilities: true` makes it stop.
3. Metrics gone after the application's pod restarted: a known limitation. Restart OBI and check that they come back.

**Operator:**

1. `kubectl describe pod <pod>`: is there an init container named `opentelemetry-auto-instrumentation*`? If not: annotation outside the pod template, wrong language, or the pod is older than the `Instrumentation`.
2. `kubectl get otelinst -A`, and the Operator's log: `kubectl logs -l app.kubernetes.io/name=opentelemetry-operator --container manager -n opentelemetry-operator-system`.
3. Injected and nothing arrives: port and protocol of that language (§4).

If the process is instrumented and the data still does not arrive, continue at hop 2 of `backends/prometheus-grafana.md` §8.1.
