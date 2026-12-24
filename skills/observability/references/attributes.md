# Attributes (labels) across all signals

Read whenever you decide which attributes to put on metrics, spans or logs, or create the `observability/attributes.yaml` catalog. The per-protocol tables (HTTP, gRPC, database, queue, LLM) are in `coverage.md`.

## Contents
1. Resource attributes vs signal attributes
2. Cardinality per signal
3. Set per type of point (see `coverage.md`)
4. Normalization
5. Custom attributes
6. Consistency across services: the catalog
7. Baggage
8. Anti-patterns

## 1. Resource attributes vs signal attributes

**Resource attributes** identify **who emits** and are the same on every signal of the process. Configure them once, preferably through environment variables (`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`) and detectors (`resourcedetection`/`k8sattributes` in the Collector).

| Attribute | Example | Required? |
|---|---|---|
| `service.name` | `checkout` | **yes** — without it, everything becomes `unknown_service` |
| `service.version` | `1.42.0` or commit SHA | yes — lets you compare deploys |
| `deployment.environment.name` | `production`, `staging` | yes — never mix environments |
| `service.namespace` | `payments` | recommended (team/domain) |
| `service.instance.id` | pod/process ID | generated automatically; beware of churn (`cost-and-cardinality.md`) |
| `cloud.region`, `cloud.provider` | `sa-east-1` | via detector |
| `k8s.namespace.name`, `k8s.pod.name`, `k8s.deployment.name` | — | via `k8sattributes` |

### When you do not control the infra

Env vars and the Collector are just ways to **deliver** the values; the one that builds the resource is the SDK, inside the process. If the infra team does not set `OTEL_RESOURCE_ATTRIBUTES` or run `resourcedetection`/`k8sattributes`, do not swap resource for label: go down the list below until one works.

1. **In code, at SDK initialization** (solves it almost always). Build the resource explicitly and merge it with the detectors — each SDK's syntax is in the language guide in `languages/`.
   - `service.version`: baked in at build time (git SHA via `ldflags`/build arg, `package.json`, `pom.xml`). Does not depend on infra.
   - `deployment.environment.name`: map the variable the app already reads (`APP_ENV`, `NODE_ENV`, `SPRING_PROFILES_ACTIVE`, `RAILS_ENV`, `ASPNETCORE_ENVIRONMENT`). Without a value, use `unknown` — never leave it absent or guess `production`.
   - `cloud.region`/`cloud.provider`: the cloud resource detectors (AWS EC2/ECS/EKS/Lambda, GCP, Azure) run **inside the process** and query the metadata endpoint; they do not need a Collector.
   - If the value may come from an env var in the future, read the env var first and use the value from code only as the default, so infra can override it without a deploy.
2. **The resource arrives, but the backend does not show it as a label** (e.g. Prometheus without `promote_resource_attributes`): the values are in `target_info`. Bring them into the query with a join — recipe in `backends/prometheus-grafana.md` (section 3). Works without touching infra; the cost is a more verbose query.
3. **Last resort: constant label on every metric** — the Prometheus exporter option that converts the resource into constant labels (Go: `WithResourceAsConstantLabels`; Collector: `resource_to_telemetry_conversion`) or the client's `const_labels`. It does not increase cardinality (one value per process), but it duplicates data. Rules:
   - Use the translated **semantic names** (`deployment_environment_name`, `service_version`, `cloud_region`), never made-up `env`, `region`, `version` — that way, when infra starts promoting the attributes, queries and dashboards stay the same.
   - Record it as debt (in the `observability/attributes.yaml` catalog or in a TODO with an owner), not as a standard.

Never solve this with a namespace in the metric name (`checkout_prod_requests`) or with one hand-picked label per metric — it becomes inconsistency across services.

**Signal attributes** describe **the event**: the route, the status, the error, the customer. They vary per request.

## 2. Cardinality per signal

Each distinct combination of metric attributes is a series stored forever (while active). On spans and logs, one more attribute is just a few bytes in an event. That is why the rule changes per signal:

| Attribute | Metric | Span | Log | Reason |
|---|:-:|:-:|:-:|---|
| `http.request.method` | ✅ | ✅ | ✅ | ~9 values |
| `http.route` (template) | ✅ | ✅ | ✅ | limited to the number of routes |
| `http.response.status_code` | ✅ | ✅ | ✅ | dozens of values |
| `error.type` (closed list) | ✅ | ✅ | ✅ | limited by design (`errors.md`) |
| `server.address` (dependency) | ✅ | ✅ | ✅ | number of dependencies |
| `url.path`, `url.full` | ❌ | ✅ | ✅ | unlimited |
| `user.id`, `tenant.id`, `order.id` | ❌ | ✅ | ✅ | unlimited — desirable on span/log |
| `session.id`, `request.id` | ❌ | ✅ | ✅ | unlimited |
| `client.address` (IP) | ❌ | ✅ | ✅ | unlimited; may be personal data |
| `user_agent.original` | ❌ | ✅ | ✅ | unlimited |
| `db.query.text` (parameterized) | ❌ | ✅ | ❌ | large; span only |
| `exception.stacktrace` | ❌ | ✅ (event) | ✅ | large |
| `feature_flag.key` + variant | ⚠️ only if few flags | ✅ | ✅ | — |
| `tenant.tier` (`free`, `pro`, `enterprise`) | ✅ | ✅ | ✅ | limited: a way to slice without cardinality |

Useful trick: when you need to slice a metric by something of high cardinality, use a **limited version** (`tenant.tier` instead of `tenant.id`, `http.response.status_code` instead of an error message).

## 3. Set per type of point

The required attributes for each entry/exit point (HTTP server and client, gRPC, database, messaging, LLM), split by signal, are in the `coverage.md` tables (section 4). Do not repeat them here; use those tables as the source.

## 4. Normalization

- **Route as a template:** `/users/{id}`, never `/users/42`. Use the routing framework's template. With no matched route (404 from a scanner), leave `http.route` **empty** — never use the path as a fallback.
- **`error.type` with closed values:** status code as a string, exception class, `timeout`, `_OTHER` (`errors.md`).
- **Raw status code:** `404`, not `4xx`. Grouping by class is the query's job; the reverse is impossible.
- **HTTP method:** the standard ones in uppercase; anything else becomes `_OTHER`.
- **Hosts and queues:** `server.address` with the logical host (`api.stripe.com`), not an IP or a URL with a path. Queue/topic names with a dynamic part (`orders-{tenant}`) need the template, not the concrete name.
- **Boolean and enum values:** lowercase and consistent (`hit`/`miss`, not `HIT`/`Miss`/`true`).

## 5. Custom attributes

1. Before creating one, look in semconv (`http.*`, `url.*`, `db.*`, `messaging.*`, `rpc.*`, `gen_ai.*`, `user.*`, `feature_flag.*`, `error.*`, `exception.*`). Do not reinvent `http.status` if `http.response.status_code` exists.
2. Use a domain namespace: `checkout.payment.method`, `checkout.cart.items_count`. Never the service name as a prefix.
3. Lowercase, dot as the namespace separator, `snake_case` inside the component.
4. Document it in the catalog (section 6): meaning, allowed values, where it can go.

## 6. Consistency across services: the catalog

The same concept needs the same name and the same values in every service; otherwise dashboards and queries break at the boundaries. Keep `observability/attributes.yaml` in the project (template in `templates/attributes.yaml`):

```yaml
attributes:
  checkout.payment.method:
    description: Payment method chosen
    type: string
    values: [card, pix, boleto, wallet]
    allowed_in: [metric, span, log]
  tenant.id:
    description: Customer identifier
    type: string
    allowed_in: [span, log]        # never on a metric
    pii: false
```

`scripts/lint_metrics.py` reads this file and flags a metric attribute outside the catalog, a value outside the list and an attribute forbidden on metrics. With `--scan src/`, it checks the tags found in the code against the nearest `observability/attributes.yaml`, treating `.` and `_` as equal (`http_route` in Prometheus is `http.route` in the catalog).

## 7. Baggage

Baggage propagates key-value pairs along with the trace context to **all** downstream services, including third parties if you propagate to them.

Use it for: business context that downstream services need as an attribute (`tenant.tier`, `synthetic=true` for test traffic).

Do not use it for:
- sensitive data (it goes in a header, to everyone, and shows up in proxy logs);
- large values (every request carries the header);
- replacing API parameters.

Baggage does **not** become an attribute by itself: copy it explicitly to the span/log where you need it (there are span processors that do this).

## 8. Anti-patterns

Details in `anti-patterns.md`: `ATR-05` (required tag missing), `ATR-01` (raw path in `http.route`), `ATR-02` (open `error.type`), `ATR-03` (tag name outside the convention or inconsistent), `ATR-04` (custom attribute that duplicates semconv), `MET-01` (high cardinality in a metric).
