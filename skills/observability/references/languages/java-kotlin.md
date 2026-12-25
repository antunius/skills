# Java and Kotlin (JVM)

Focus frameworks: Spring Boot, Quarkus, Micrometer.

## 0. Header

- **Checked in:** 2026-11, against opentelemetry.io/docs/zero-code/java and the project's blog.
- **Versions:** Java agent **2.x** (3.0 was announced for Oct/2026 — check whether it is out and what changed in the configuration); SDK/API 1.x. Versions before 2.26.1 have a CVE in the RMI instrumentation — upgrade. Spring Boot 4 ships its own `spring-boot-starter-opentelemetry` (check its stability). Check the numbers on Maven Central.
- **Docs:** https://opentelemetry.io/docs/zero-code/java/agent/ · https://opentelemetry.io/docs/zero-code/java/spring-boot-starter/ · https://opentelemetry.io/docs/languages/java/

## 1. Detect

- **Manifests:** `pom.xml`, `build.gradle(.kts)`.
- **Existing instrumentation:** `io.opentelemetry`, `micrometer-*` (`micrometer-registry-prometheus`, `micrometer-tracing-bridge-otel/brave`), `spring-boot-starter-actuator`, `dd-java-agent`, `newrelic`, `elastic-apm-agent`, `sentry`. Look for `-javaagent:` in the Dockerfile, scripts and `JAVA_TOOL_OPTIONS`.
- **Entries:** `@RestController`/`@GetMapping`/`@PostMapping`, `RouterFunction`, JAX-RS `@Path` (Quarkus), `@KafkaListener`, `@RabbitListener`, `@SqsListener`, `@JmsListener`, `@Scheduled`, Quartz, gRPC `BindableService`.
- **Exits:** `RestTemplate`, `RestClient`, `WebClient`, `HttpClient` (JDK), OkHttp, Feign; JDBC/JPA/Hibernate, R2DBC, Lettuce/Jedis, Mongo; `KafkaTemplate`, `RabbitTemplate`; AWS SDK; LLM SDKs (Spring AI, LangChain4j).

## 2. Setup

**Java agent (recommended default):**

```bash
curl -L -o opentelemetry-javaagent.jar \
  https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases/latest/download/opentelemetry-javaagent.jar
# pin the version in production (download a specific release)

export OTEL_SERVICE_NAME=checkout
export OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=production,service.version=1.42.0
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318      # the agent uses http/protobuf by default
java -javaagent:./opentelemetry-javaagent.jar -jar app.jar
```

The agent instruments HTTP, JDBC, Kafka, executors, logs (Logback/Log4j) and exports traces, metrics and logs through OTLP.

**Spring Boot starter** (`io.opentelemetry.instrumentation:opentelemetry-spring-boot-starter`, through the BOM): for **native images** (GraalVM), where the agent does not work, or when you cannot use `-javaagent`. Covers fewer libraries than the agent.

**Spring Boot with Micrometer** (Actuator): if the project already uses Micrometer, see section 9.

## 3. Resource attributes

Through a variable (`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`) or system properties (`-Dotel.service.name=…`). `service.version`: inject it at build time (environment variable in the container).

## 4. Auto-instrumentation

| Type | Covered by the agent | Note |
|---|---|---|
| HTTP server | Spring MVC/WebFlux, Servlet, JAX-RS, Vert.x, Netty | `http.route` from the controller's template |
| HTTP client | RestTemplate, RestClient, WebClient, JDK HttpClient, OkHttp, Apache | propagates to every destination — restrict it (section 6) |
| Database | JDBC, R2DBC, Hibernate, Mongo, Lettuce, Jedis | parameterized query |
| Queue | Kafka (clients, Spring Kafka), RabbitMQ, JMS, SQS | propagation through headers included |
| Executors / async | `ExecutorService`, `CompletableFuture`, virtual threads, Reactor, Kotlin coroutines | context propagated |
| Logs | Logback, Log4j2 | MDC with `trace_id`/`span_id` + OTLP export |
| `@Scheduled` | yes | span per run |

## 5. Metrics

With the agent, use the API through `GlobalOpenTelemetry` (the agent registers the implementation):

```java
Meter meter = GlobalOpenTelemetry.getMeter("checkout");

List<Double> secondsBuckets = List.of(0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0);
DoubleHistogram paymentDuration = meter.histogramBuilder("checkout.payment.duration")
    .setUnit("s").setDescription("Time to authorize the payment")
    .setExplicitBucketBoundariesAdvice(secondsBuckets)
    .build();
LongCounter ordersCreated = meter.counterBuilder("checkout.orders.created").setUnit("{order}").build();
meter.gaugeBuilder("checkout.pool.connections.used").setUnit("{connection}").ofLongs()
    .buildWithCallback(m -> m.record(pool.getActiveConnections()));

ordersCreated.add(1, Attributes.of(AttributeKey.stringKey("checkout.payment.method"), "pix"));
```

Kotlin: same API (`meter.counterBuilder(...).build()`).

**With Micrometer** (Spring Boot/Actuator, Quarkus, Micronaut): lowercase dotted names **without a suffix** — the Prometheus registry adds `_total`, `_seconds`, `_count`, `_sum`, `_max`. Create each metric **once** (field or bean), with all the tag keys:

```java
private final Counter ordersPix;
private final Timer paymentDuration;

CheckoutService(MeterRegistry registry) {
    ordersPix = Counter.builder("checkout.orders.created")
        .description("Orders created")                        // no baseUnit: it enters the name (…_created_orders_total)
        .tag("checkout.payment.method", "pix")
        .register(registry);
    paymentDuration = Timer.builder("checkout.payment.duration")
        .publishPercentileHistogram()                         // without it: only count/sum/max (MET-10)
        .serviceLevelObjectives(Duration.ofMillis(300))       // bucket at the SLO threshold
        .register(registry);
}
```

- Tag with a dynamic value: `registry.counter("checkout.orders.created", "checkout.payment.method", method)` — but **the same keys everywhere** (`MET-11`).
- `@Timed`/`@Counted` only work with `TimedAspect`/`CountedAspect` registered as beans (Spring Boot 3.2+ registers them with `management.observations.annotations.enabled=true`); use `@Timed(value = "…", histogram = true)`.
- Histogram through a property, without touching the code: `management.metrics.distribution.percentiles-histogram.checkout.payment.duration=true` (matches by prefix) and `management.metrics.distribution.slo.checkout.payment.duration=300ms`.

### 5.1 Feign and other HTTP clients

Every client method needs rate, error rate and latency **per endpoint** (`DSH-08`). The names depend on how it is instrumented; check with `curl -s localhost:8080/actuator/prometheus | grep -E '^(http_client|feign)'` before writing a query.

| Instrumentation | Prometheus metric | Client · endpoint · status labels | Error |
|---|---|---|---|
| OTel agent | `http_client_request_duration_seconds` | `server_address` · `http_request_method` (`url_template` only if available) · `http_response_status_code` | `error_type!=""` |
| Spring Cloud OpenFeign + `feign-micrometer` with Actuator (`MicrometerObservationCapability`) | `http_client_requests_seconds` | `clientName` (interface, with package) · `http_method`, `http_url` (template) · `http_status_code` | `http_status_code!~"[123].."` (`CLIENT_ERROR` = no response) |
| Same, with `SpringCompatibleFeignObservationConvention` (Feign ≥ 13.19, opt-in, experimental) | `http_client_requests_seconds` | `client_name` (host) · `method`, `uri` · `status` | `outcome!~"SUCCESS\|REDIRECTION\|INFORMATIONAL"` |
| `RestClient`, `RestTemplate`, `WebClient` (built from Spring's injected builder) | `http_client_requests_seconds` | `client_name` (host) · `method`, `uri` · `status` | same as above |
| Feign without an `ObservationRegistry` (`MicrometerCapability`) | `feign_Client_seconds` and variations | `client` · `method` (Java method) · `host` | separate response code counter; prefer the observation |

- **Without `io.github.openfeign:feign-micrometer` on the classpath, Feign emits no metric at all.** It is the most common gap: add the dependency, do not look for the number at the proxy.
- **Percentiles** need `management.metrics.distribution.percentiles-histogram.http.client.requests=true` (`MET-10`).
- **Feign and `RestClient`/`WebClient` in the same application** use the same name with different keys: the Prometheus registry keeps the first and drops the other (`MET-11`). Align with the Spring-compatible convention (check that your Spring Cloud version brings Feign ≥ 13.19) or with a common `ObservationConvention`.
- `http_url` must be the template (`/v1/stock/{sku}`). A method that receives a `URI` or builds the path by hand brings the raw value (`ATR-01`).
- The Feign observation measures each HTTP attempt; retries add up. The circuit breaker appears in `resilience4j_circuitbreaker_*`.

```promql
# rate, error rate and p95 of each endpoint of a Feign client (default keys)
sum by (http_method, http_url) (rate(http_client_requests_seconds_count{application="orders", clientName="com.example.orders.PaymentClient"}[5m]))
sum by (http_method, http_url) (rate(http_client_requests_seconds_count{application="orders", clientName="com.example.orders.PaymentClient", http_status_code!~"[123].."}[5m]))
  / sum by (http_method, http_url) (rate(http_client_requests_seconds_count{application="orders", clientName="com.example.orders.PaymentClient"}[5m]))
histogram_quantile(0.95, sum by (le, http_method, http_url) (rate(http_client_requests_seconds_bucket{application="orders", clientName="com.example.orders.PaymentClient"}[5m])))
```

In `gen_dashboard.py`: `convention: micrometer` and `kind: feign` (or `kind: http` with the Spring-compatible keys).

### 5.2 What the shared dashboard needs from a Spring Boot service

`templates/shared-dashboards/micrometer.dashboard.yaml` (`dashboards.md` §2.1) works without a YAML per service if every one has:

```yaml
management:
  endpoints.web.exposure.include: health,prometheus
  metrics:
    tags: {application: "${spring.application.name}", env: "${APP_ENV:local}"}
    distribution.percentiles-histogram:      # without it there is no p95/p99 (MET-10)
      http.server.requests: true
      http.client.requests: true
      spring.kafka.listener: true
      spring.kafka.template: true
      spring.data.repository.invocations: true
server.tomcat.mbeanregistry.enabled: true    # off by default: without it there is no tomcat_threads_*
```

| Row | Metric | Detail |
|---|---|---|
| Consumers, producers | `spring_kafka_listener_seconds`, `spring_kafka_template_seconds` | plain timer: `name`, `result`. With `observationEnabled`: `spring_kafka_listener_id`, `messaging_source_name`, `error`. The queries accept both |
| Lag | `kafka_consumer_fetch_manager_records_lag_max` | number of messages, `NaN` until the first fetch; prefer the age of the oldest message |
| Database | `spring_data_repository_invocations_seconds` | Spring Data repositories only; `JdbcTemplate` needs its own timer or the OTel agent |
| Runtime | `jvm_*`, `hikaricp_connections_*`, `process_files_*` | on by default |
| Server threads | `tomcat_threads_busy_threads`, `tomcat_threads_config_max_threads` | needs `mbeanregistry` above. Netty, Jetty and Undertow: use `saturation` |
| Versions | a common tag, e.g. `version` | optional; declare it in `version_label` |
| Circuit breakers | `resilience4j_circuitbreaker_*`, `resilience4j_retry_calls_total` | `resilience4j-micrometer`; `blocks: [circuit_breaker]` |

With the OTel agent, the Tomcat threads (`tomcat.thread.busy.count`, `tomcat.thread.limit`) come from JMX: `OTEL_JMX_TARGET_SYSTEM=tomcat`.

**Views and temporality** with the agent: `otel.instrumentation.*` properties, `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE`; the buckets of the agent's HTTP metrics already follow semconv. Custom Views: agent extension or manual SDK (check the "extensions" documentation).

## 6. Traces

```java
Tracer tracer = GlobalOpenTelemetry.getTracer("checkout");

public Authorization authorize(Order order) {
    Span span = tracer.spanBuilder("checkout.payment.authorize").startSpan();
    try (Scope scope = span.makeCurrent()) {
        span.setAttribute("order.id", order.id());
        return gateway.authorize(order);
    } catch (GatewayTimeoutException e) {
        span.recordException(e);
        span.setStatus(StatusCode.ERROR, "gateway timeout");
        throw e;
    } finally {
        span.end();
    }
}
```

Shortcut with the agent (`opentelemetry-instrumentation-annotations`):

```java
@WithSpan("checkout.payment.authorize")
public Authorization authorize(@SpanAttribute("order.id") String orderId) { … }
```

**Manual propagation** (library that is not instrumented):

```java
TextMapPropagator p = GlobalOpenTelemetry.getPropagators().getTextMapPropagator();
p.inject(Context.current(), headers, (carrier, key, value) -> carrier.put(key, value));
Context remote = p.extract(Context.current(), headers, mapGetter);
Span span = tracer.spanBuilder("process orders").setSpanKind(SpanKind.CONSUMER)
    .addLink(Span.fromContext(remote).getSpanContext()).startSpan();
```

**Async context:** the agent covers executors, `CompletableFuture`, Reactor and virtual threads. Without the agent: `Context.taskWrapping(executor)`. **Kotlin coroutines:** without the agent, `withContext(Context.current().asContextElement())` (`opentelemetry-extension-kotlin`).

**Restricting propagation to internal domains:** the agent injects into every HTTP client; for third parties, remove the headers in an interceptor of the client used for external APIs or use a custom propagator through an extension.

## 7. Logs

- The agent injects `trace_id`, `span_id`, `trace_flags` into the **MDC** (Logback/Log4j2) and exports logs through OTLP (`OTEL_LOGS_EXPORTER=otlp`; set `none` if you use stdout + `filelog`).
- JSON: Spring Boot 3.4+ has native structured logging (`logging.structured.format.console=ecs` or `logstash`); or `logstash-logback-encoder`.

```java
log.atError().setMessage("payment failed")
   .addKeyValue("order.id", order.id()).addKeyValue("error.type", "timeout").log();   // SLF4J 2
```

## 8. Errors

- Spring: `@RestControllerAdvice` with `@ExceptionHandler` — logs once, records on the current span (`Span.current().recordException(e)`), responds. The agent already marks 5xx.
- `error.type` = `e.getClass().getName()`.
- Global handler: `Thread.setDefaultUncaughtExceptionHandler`.

## 9. Coexisting with what is already there

- **Micrometer + Actuator already in use:** keep them. Options: (a) agent for traces/logs and Micrometer for metrics, exporting through `micrometer-registry-otlp` or Prometheus; (b) Micrometer Tracing with `micrometer-tracing-bridge-otel`. Do **not** enable the agent and Micrometer Tracing exporting the same spans (duplicated traces). When evaluating, check the agent's Micrometer bridge (`otel.instrumentation.micrometer.enabled`) in the version used.
- Micrometer names (`http.server.requests`) differ from semconv (`http.server.request.duration`): keep the existing standard; do not rename without a migration.
- `dd-java-agent`/`newrelic`: **never two agents** in the same JVM.

## 10. Shutting down safely

The agent flushes on JVM shutdown. Manual SDK: `openTelemetrySdk.close()` in a shutdown hook. Short jobs (a `main` that ends): ensure `close()`/`forceFlush()`.

## 11. Tests

```java
@RegisterExtension
static final OpenTelemetryExtension otel = OpenTelemetryExtension.create();   // opentelemetry-sdk-testing

@Test
void authorizeCreatesSpan() {
    var service = new PaymentService(otel.getOpenTelemetry().getTracer("test"));
    service.authorize(order);
    assertThat(otel.getSpans()).singleElement()
        .satisfies(s -> assertThat(s.getName()).isEqualTo("checkout.payment.authorize"));
    // otel.getMetrics() for metrics
}
```

Inject `Tracer`/`Meter` (instead of the static `GlobalOpenTelemetry`) into the classes you want to test.

**Micrometer** — `SimpleMeterRegistry` (without Spring) or `@AutoConfigureObservability` + an injected `MeterRegistry` (with `@SpringBootTest`):

```java
@Test
void createOrderCountsByMethod() {
    var registry = new SimpleMeterRegistry();
    var service = new CheckoutService(registry);
    service.createOrder(pixOrder);
    assertThat(registry.get("checkout.orders.created")
        .tag("checkout.payment.method", "pix").counter().count()).isEqualTo(1.0);
    assertThat(registry.get("checkout.payment.duration").timer().count()).isEqualTo(1);
}

@Test
void failedPaymentIsRecordedWithError() {                     // test the error path too
    var registry = new SimpleMeterRegistry();
    assertThrows(PaymentException.class, () -> new CheckoutService(registry).createOrder(declinedOrder));
    assertThat(registry.get("checkout.payment.duration").tag("error.type", "PaymentException")
        .timer().count()).isEqualTo(1);
}
```

`registry.get(...)` throws `MeterNotFoundException` saying what did not match (name or tag). In `@SpringBootTest` the in-memory `MeterRegistry` works, but **export** is off (no `/actuator/prometheus`); to test the endpoint, use `@AutoConfigureObservability` (check the annotation name in your Spring Boot version).

## 12. Pitfalls

- Two agents in the same JVM, or agent + Micrometer Tracing exporting the same spans.
- `-javaagent` in the wrong place (after `-jar`): it has to come before.
- Native image (GraalVM): the agent does not work → starter.
- `http.route` missing on routes registered by custom filters/servlets.
- Major agent upgrades (2.x → 3.x) change property names and defaults — read the migration notes.
- **Micrometer:** `Timer` without `publishPercentileHistogram` (only count/sum/max, `MET-10`); same metric with different tag keys (`MET-11` — the Prometheus registry drops the registration that arrives later and logs a warning); `@Timed` without `TimedAspect` (measures nothing, with no error); metric created inside the method (it only appears after the 1st call and rebuilds the builder on every call); `MeterFilter.deny()`/`management.metrics.enable.<prefix>=false` hiding the metric; actuator without `prometheus` in `management.endpoints.web.exposure.include`.

## 13. Verify locally

```bash
OTEL_TRACES_EXPORTER=logging OTEL_METRICS_EXPORTER=logging OTEL_LOGS_EXPORTER=logging \
  java -javaagent:./opentelemetry-javaagent.jar -jar app.jar
# or point to the local stack (docker-compose.observability.yaml) and check in Grafana
```

(The name of the console exporter in the agent can be `logging` or `console` depending on the version — check.)

### Verifying a metric (Micrometer + Actuator)

The six steps of the checklist in `metrics.md` §12, with the Spring commands. Prerequisite: `management.endpoints.web.exposure.include=health,metrics,prometheus` (and `micrometer-registry-prometheus` on the classpath for step 2).

```bash
# 1. Does it exist? (list of names and detail with the tags seen)
curl -s localhost:8080/actuator/metrics | jq -r '.names[]' | grep checkout
curl -s localhost:8080/actuator/metrics/checkout.orders.created | jq
#   measurements: COUNT/TOTAL_TIME/MAX · availableTags: keys and values seen so far
curl -s 'localhost:8080/actuator/metrics/checkout.orders.created?tag=checkout.payment.method:pix' | jq

# 2–4. Format Prometheus will collect: final name, TYPE, buckets and labels
curl -s localhost:8080/actuator/prometheus | grep -E '^(# TYPE )?checkout_'
#   # TYPE checkout_orders_created_total counter
#   checkout_orders_created_total{application="checkout",checkout_payment_method="pix"} 3.0
#   checkout_payment_duration_seconds_bucket{le="0.3",…}   ← no _bucket = MET-10

# 5. Does the value move? exercise it and compare
before=$(curl -s localhost:8080/actuator/prometheus | grep '^checkout_orders_created_total{' | awk '{s+=$2} END {print s}')
curl -s -X POST localhost:8080/orders -d @order-pix.json -H 'content-type: application/json' >/dev/null
after=$(curl -s localhost:8080/actuator/prometheus | grep '^checkout_orders_created_total{' | awk '{s+=$2} END {print s}')
echo "before=$before after=$after"
```

```promql
# 6. Does it reach the backend, within budget?
up{job="checkout"}
sum by (checkout_payment_method) (rate(checkout_orders_created_total[5m]))
histogram_quantile(0.99, sum by (le) (rate(checkout_payment_duration_seconds_bucket[5m])))
count({__name__=~"checkout_.*"})
```

If the metric does not show up in step 1: missing `@Timed` aspect, code not executed yet (metric created on demand), a `MeterFilter` denying it, or a class instantiated outside Spring with another `MeterRegistry`. Shows up in step 1 but disappears in 2: inconsistent tags (`MET-11` — look for "same set of tag keys" in the log) or a filter only on the Prometheus registry. Also run `python scripts/lint_metrics.py --scan src/` — it recognizes Micrometer and reads `application*.yml|properties` for the histogram.

With **OTLP** (`micrometer-registry-otlp`) instead of Prometheus: verify in the Collector (`debug` exporter) or in the local stack, not in `/actuator/prometheus`.
