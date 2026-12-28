# Coverage: entry and exit points

First artifact of the `plan` and `audit` modes. It ensures that every point where work comes into (inbound) or leaves (outbound) the service is covered, and shows the gaps in a matrix saved to `observability/coverage.md` (template `templates/coverage.md`).

## Contents
1. Inbound inventory
2. Outbound inventory
3. Mandatory minimum per point
4. Attributes per protocol and per signal
5. Coverage matrix
6. How to find the points in the code
7. Auto-instrumentation vs manual
8. Critical vs non-critical dependencies

## 1. Inbound inventory

Everything that **starts** work in the service:

- HTTP server (REST, GraphQL, received webhooks);
- gRPC server;
- WebSocket / SSE (connection and messages);
- queue or stream consumer (Kafka, RabbitMQ, SQS, Pub/Sub, NATS, Redis Streams);
- cron, scheduler, scheduled jobs;
- CLI and batch jobs triggered manually or by an orchestrator.

## 2. Outbound inventory

Everything the service **calls**:

- HTTP/gRPC client to internal services;
- database (SQL, NoSQL) and cache (Redis, Memcached);
- queue or stream producer;
- object storage (S3, GCS, Blob);
- third-party APIs (payment, e-mail, SMS, maps, anti-fraud);
- LLM providers;
- authentication/identity services, DNS, feature flags.

## 3. Mandatory minimum per point

For each row of the inventory:

1. **Duration metric (histogram) with `error.type`** — by itself it gives rate, errors and duration (RED).
2. **Span of the correct kind** — `SERVER` or `CONSUMER` on entry; `CLIENT` or `PRODUCER` on exit.
3. **Propagated context** — extracted on entry, injected on exit (HTTP headers, gRPC metadata, message headers).
4. **Correlated error log** — with `trace_id`, once, at the edge (`errors.md`).
5. **Error classification defined** — what counts as an error at this point, by protocol and side (`errors.md`).

## 4. Attributes per protocol and per signal

The attributes marked ✅ in the Metric column are **required**: a metric without them is a finding (`ATR-05`). The machine-readable version, with the Micrometer and Feign equivalents, is `templates/required-tags.yaml`, used by `lint_metrics.py`.

OpenTelemetry semconv names. ✅ = yes, ❌ = never, "redacted" = only after removing secrets.

### HTTP — inbound (server)

Metric: `http.server.request.duration` (unit `s`). Span name: `{method} {route}` — e.g. `GET /users/{id}` — never the URL.

| Attribute | Metric | Span | Log (wide event) | Note |
|---|:-:|:-:|:-:|---|
| `http.request.method` | ✅ | ✅ | ✅ | a non-standard method becomes `_OTHER` |
| `http.route` | ✅ | ✅ | ✅ | template (`/users/{id}`), never the raw path |
| `http.response.status_code` | ✅ | ✅ | ✅ | raw code (`404`), not converted to a class |
| `error.type` | ✅ | ✅ | ✅ | only when it is an error (`errors.md`) |
| `url.scheme`, `network.protocol.version` | ✅ | ✅ | — | |
| `url.path` | ❌ | ✅ | ✅ | high cardinality |
| `url.query` | ❌ | ✅ redacted | ✅ redacted | sensitive parameters become `REDACTED` |
| `client.address`, `user_agent.original` | ❌ | ✅ | ✅ | an IP may be personal data |
| `http.request.body.size`, `http.response.body.size` | optional | ✅ | ✅ | |
| headers | ❌ | opt-in, allowlist | opt-in, allowlist | never `Authorization` or `Cookie` |

### HTTP — outbound (client)

Metric: `http.client.request.duration` (unit `s`). Span name: `{method}` or `{method} {url.template}` when there is a template — e.g. `POST /v1/charges/{id}`.

| Attribute | Metric | Span | Log | Note |
|---|:-:|:-:|:-:|---|
| `http.request.method` | ✅ | ✅ | ✅ | |
| `server.address`, `server.port` | ✅ | ✅ | ✅ | identifies the dependency |
| `http.response.status_code` | ✅ | ✅ | ✅ | here **4xx is an error too** |
| `error.type` | ✅ | ✅ | ✅ | includes `timeout` and connection errors without a status |
| `url.template` | ✅ if known | ✅ | ✅ | e.g. `/v1/charges/{id}` |
| `url.full` | ❌ | ✅ redacted | ✅ redacted | remove `user:password@` and tokens from the query |
| `http.request.resend_count` | ❌ | ✅ | ✅ | retries (`errors.md`) |

### gRPC

Metrics: `rpc.server.duration` / `rpc.client.duration` (the RPC semconv is under review — check the SDK version). Span: `{rpc.service}/{rpc.method}`.

| Attribute | Metric | Span | Log |
|---|:-:|:-:|:-:|
| `rpc.system` (`grpc`) | ✅ | ✅ | ✅ |
| `rpc.service`, `rpc.method` | ✅ | ✅ | ✅ |
| `rpc.grpc.status_code` | ✅ | ✅ | ✅ |
| `error.type` | ✅ | ✅ | ✅ |
| `server.address` (client) | ✅ | ✅ | ✅ |
| messages/payload | ❌ | opt-in | ❌ |

### Database (client)

Metric: `db.client.operation.duration`. Span: `{db.operation.name} {db.collection.name}` — e.g. `SELECT orders`.

| Attribute | Metric | Span | Log | Note |
|---|:-:|:-:|:-:|---|
| `db.system.name` | ✅ | ✅ | ✅ | `postgresql`, `redis`… |
| `db.namespace` | ✅ | ✅ | ✅ | database name |
| `db.operation.name` | ✅ | ✅ | ✅ | `SELECT`, `GET` |
| `db.collection.name` | ✅ | ✅ | ✅ | table/collection |
| `server.address` | ✅ | ✅ | ✅ | |
| `error.type` | ✅ | ✅ | ✅ | |
| `db.query.text` | ❌ | ✅ **parameterized, no values** | ❌ | never with literals (PII) |
| `db.response.returned_rows` | ❌ | ✅ | ✅ | |

### Messaging

Metrics: `messaging.client.operation.duration`, `messaging.process.duration`, `messaging.client.sent.messages`, `messaging.client.consumed.messages`. Span: `{operation} {destination}` — e.g. `send orders`, `process orders`.

| Attribute | Metric | Span | Log | Note |
|---|:-:|:-:|:-:|---|
| `messaging.system` | ✅ | ✅ | ✅ | `kafka`, `rabbitmq`, `aws_sqs` |
| `messaging.destination.name` | ✅ | ✅ | ✅ | template if it has a dynamic part |
| `messaging.operation.type` | ✅ | ✅ | ✅ | `send`, `receive`, `process`, `settle` |
| `messaging.consumer.group.name` | ✅ | ✅ | ✅ | inbound |
| `error.type` | ✅ | ✅ | ✅ | |
| `messaging.message.id` | ❌ | ✅ | ✅ | |
| `messaging.batch.message_count` | ❌ | ✅ | ✅ | |

### LLM

Metrics: `gen_ai.client.operation.duration`, `gen_ai.client.token.usage`. Details in `llm.md`.

| Attribute | Metric | Span | Log | Note |
|---|:-:|:-:|:-:|---|
| `gen_ai.provider.name` | ✅ | ✅ | ✅ | |
| `gen_ai.request.model` / `gen_ai.response.model` | ✅ | ✅ | ✅ | |
| `gen_ai.operation.name` | ✅ | ✅ | ✅ | `chat`, `embeddings` |
| `gen_ai.token.type` | ✅ (on the token metric) | — | — | `input`/`output` |
| `gen_ai.usage.input_tokens`/`output_tokens` | — | ✅ | ✅ | |
| `error.type` | ✅ | ✅ | ✅ | includes 429 |
| prompt and response | ❌ | opt-in, redacted | opt-in, redacted | PII and cost |

### Rules that go with the tables

- **404 with no matched route:** `http.route` stays empty. A URL scanner hitting `/wp-admin`, `/.env`… must not become a new series.
- **URL redaction** at the source, with the Collector processor as a second barrier. Default list of sensitive parameters: `token`, `access_token`, `api_key`, `key`, `sig`, `signature`, `password`, `secret`, `code`, `X-Amz-Signature`, `X-Goog-Signature`.
- **The access log uses the same field names** as the span, so queries can be crossed between logs and traces.

## 5. Coverage matrix

Rows = points; columns = requirements. Legend: ✅ covered · ⚠️ partial (explain) · ❌ missing · — not applicable.

| Point | Type | Metric | Span | Propagation | Correlated log | Classified error | SLO | Alert |
|---|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| `POST /checkout` | inbound HTTP | ✅ | ✅ | ✅ | ⚠️ no `trace_id` | ❌ 4xx counts as error | ✅ | ✅ |
| `orders` (consumer) | inbound queue | ❌ | ✅ | ❌ headers not extracted | ✅ | ❌ | — | ❌ |
| Stripe API | outbound HTTP | ✅ | ✅ | — third party | ✅ | ✅ | critical → in the SLI | ⚠️ no runbook |
| PostgreSQL | outbound database | ✅ | ✅ | — | ✅ | ✅ | — | — |
| nightly report | inbound cron | ❌ | ❌ | — | ⚠️ success only | ❌ | — | ❌ no absence alert |

Below the matrix, list the gaps in order of impact, each with the fix and the anti-pattern ID when there is one.

## 6. How to find the points in the code

Search in a neutral way (exact patterns per language in `languages/<x>.md`):

- **Routes:** the framework's route/handler registration, route decorators/annotations, route files, OpenAPI/`.proto` specification.
- **HTTP/gRPC clients:** client instantiation, internal wrappers ("ApiClient", "HttpService"), generated stubs.
- **Database and cache:** connection strings, pools, ORMs, Redis clients.
- **Queues:** creation of producers/consumers, listener decorators, topic configuration.
- **Schedules:** crontab, `schedule`, Celery beat, `@Scheduled`, k8s CronJobs, workflows.
- **Third parties:** payment, e-mail and LLM SDKs; environment variables with `API_KEY`/`_URL`.
- **Infra:** `docker-compose`, manifests and environment variables reveal dependencies that the code hides behind abstractions.

## 7. Auto-instrumentation vs manual

Auto-instrumentation covers HTTP/gRPC servers of popular frameworks, standard HTTP clients and database drivers well. It usually falls short on:

- **custom HTTP clients** or less common libraries;
- **third-party SDKs** that use their own transport;
- **queues** — many integrations create spans but do not propagate context through the headers, or do not connect the consumer to the producer;
- **cron and jobs** — there is no "request" to instrument;
- **business operations** — auto-instrumentation does not know what "authorize payment" is.

**The code cannot be changed, or there are many services on Kubernetes:** `zero-code.md` (Operator, eBPF). It covers less than an agent plus manual instrumentation; its §5 says which rows stay ❌.

For each ⚠️/❌ row in the matrix, decide: enable the library's instrumentation, wrap the client, or instrument by hand.

## 8. Critical vs non-critical dependencies

- **Critical:** if it fails, the user journey fails (payment gateway in checkout, main database). It goes into the journey SLI and has an alert.
- **Non-critical:** has a fallback or is asynchronous (product recommendations, sending e-mail). It stays on the dashboard; alert only if the fallback also fails or the queue piles up.

Mark the criticality in the matrix (SLO column) — it decides what goes to `slo.md` and `alerting.md`.
