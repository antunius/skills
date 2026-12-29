# Java/Spring — implementing the patterns

Baseline: Spring Boot 3.x, Java 17+. **Check the versions in `pom.xml`/`build.gradle` before writing**: property names and builder methods change between minors (e.g. `RestTemplateBuilder.setConnectTimeout` was deprecated in Boot 3.4 in favor of `connectTimeout`; Boot 3.4 introduced `spring.http.client.*`). When in doubt, prefer configuring in code (stable) and consult the documentation for the version.

## 1. Dependencies

```xml
<dependency><groupId>io.github.resilience4j</groupId><artifactId>resilience4j-spring-boot3</artifactId></dependency>
<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-aop</artifactId></dependency>
<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-actuator</artifactId></dependency>
<!-- tests -->
<dependency><groupId>org.testcontainers</groupId><artifactId>toxiproxy</artifactId><scope>test</scope></dependency>
<dependency><groupId>org.wiremock.integrations.testcontainers</groupId><artifactId>wiremock-testcontainers-module</artifactId><scope>test</scope></dependency>
<!-- only in the chaos profile -->
<dependency><groupId>de.codecentric</groupId><artifactId>chaos-monkey-spring-boot</artifactId></dependency>
```
Pin versions through the project's BOM or the latest compatible one on Maven Central. Without the AOP starter, the Resilience4j annotations **do nothing** (with no error).

## 2. Timeouts per client

| Client | Where | Dangerous default |
|---|---|---|
| `RestTemplate` / `RestClient` | request factory | `SimpleClientHttpRequestFactory` without a timeout = infinite |
| `WebClient` (Reactor Netty) | `HttpClient` | without `responseTimeout` = waits forever |
| OpenFeign | `spring.cloud.openfeign.client.config.<client>` | read 60 s |
| HikariCP | `spring.datasource.hikari.connection-timeout` | 30 s to get a connection |
| JDBC statement | `statement_timeout`/`query.timeout` | no limit |
| Redis (Lettuce) | `spring.data.redis.timeout` | 60 s |
| Kafka producer | `max.block.ms`, `delivery.timeout.ms` | `send()` blocks up to 60 s with the broker down |

```java
@Bean
RestClient shippingClient(RestClient.Builder builder, @Value("${shipping.url}") String url) {
    var http = HttpClient.newBuilder().connectTimeout(Duration.ofMillis(500)).build();
    var factory = new JdkClientHttpRequestFactory(http);
    factory.setReadTimeout(Duration.ofMillis(800));
    return builder.baseUrl(url).requestFactory(factory).build();
}

@Bean // RestTemplate (Boot 3.4+: connectTimeout/readTimeout; before: setConnectTimeout/setReadTimeout)
RestTemplate paymentRestTemplate(RestTemplateBuilder b) {
    return b.connectTimeout(Duration.ofMillis(500)).readTimeout(Duration.ofSeconds(2)).build();
}

@Bean
WebClient stockWebClient(WebClient.Builder b) {
    var http = reactor.netty.http.client.HttpClient.create()
        .option(ChannelOption.CONNECT_TIMEOUT_MILLIS, 500)
        .responseTimeout(Duration.ofMillis(800));
    return b.clientConnector(new ReactorClientHttpConnector(http)).build();
}
```

```yaml
spring:
  cloud.openfeign.client.config:
    shipping: { connect-timeout: 500, read-timeout: 800 }      # ms
  datasource:
    url: jdbc:postgresql://db:5432/app?options=-c%20statement_timeout=5000
    hikari: { connection-timeout: 2000, maximum-pool-size: 10 }
  transaction.default-timeout: 10                            # s
  data.redis: { timeout: 200ms, connect-timeout: 500ms }
  kafka.producer.properties:
    max.block.ms: 2000
    delivery.timeout.ms: 10000
    request.timeout.ms: 3000
```

## 3. Resilience4j

Commented base configuration in `templates/resilience4j.application.yaml`. Usage:

```java
@Service
class ShippingService {
    private final RestClient shipping;

    @Retry(name = "shipping", fallbackMethod = "estimatedShipping")   // outermost layer: only after the attempts
    @CircuitBreaker(name = "shipping")
    @Bulkhead(name = "shipping")
    public Quote quote(Order p) {
        return shipping.post().uri("/quotes").body(p).retrieve().body(Quote.class);
    }

    // same signature + the exception as the last parameter; be specific about the type
    private Quote estimatedShipping(Order p, CallNotPermittedException e) { return Quote.estimated(p); }
    private Quote estimatedShipping(Order p, ResourceAccessException e)  { return Quote.estimated(p); }
}
```

Pitfalls:
- **Fallback on the inner layer:** with `@Retry` on the method, `fallbackMethod` goes on the `@Retry`. On the `@CircuitBreaker`, the fallback answers first, the retry sees a success and **never tries again**. The exception is a fallback there that takes only `CallNotPermittedException`: other failures still reach the retry. Without `@Retry`, it goes on the `@CircuitBreaker`.
- **Self-invocation:** calling `this.quote()` from another method of the same class bypasses the proxy — no pattern is applied. Call it from another bean.
- **Exceptions:** explicit `retry-exceptions` and `record-exceptions` (I/O, 5xx). `ignore-exceptions` for business errors and 4xx (`HttpClientErrorException`), and `CallNotPermittedException` in the retry.
- **4xx/5xx in RestClient:** `retrieve()` throws `HttpClientErrorException` (4xx) and `HttpServerErrorException` (5xx) — they can be separated by type in the configuration.
- **TimeLimiter** only applies to methods that return `CompletableFuture`/reactive types; it does not cancel blocking I/O. The real timeout lives in the client (§2).
- **Metrics:** with Actuator + Micrometer, `resilience4j_circuitbreaker_state`, `resilience4j_circuitbreaker_calls_seconds`, `resilience4j_retry_calls_total`, `resilience4j_bulkhead_available_concurrent_calls`. Expose `management.endpoints.web.exposure.include: health,prometheus,circuitbreakers`. Alerts: `observability` skill.

**Spring Retry** (if that is what the project uses): `@Retryable(retryFor = {ResourceAccessException.class}, noRetryFor = {HttpClientErrorException.class}, maxAttempts = 3, backoff = @Backoff(delay = 200, multiplier = 2, random = true))` + `@Recover`. `random = true` is the jitter.

## 4. Kafka (Spring Kafka)

**Error handler with DLT and backoff:**
```java
@Bean
DefaultErrorHandler errorHandler(KafkaTemplate<Object, Object> template) {
    var recoverer = new DeadLetterPublishingRecoverer(template);   // publishes to <topic>-dlt (Spring Kafka 3.x)
    var backoff = new ExponentialBackOffWithMaxRetries(3);
    backoff.setInitialInterval(500); backoff.setMultiplier(2); backoff.setMaxInterval(5000);
    var handler = new DefaultErrorHandler(recoverer, backoff);
    handler.addNotRetryableExceptions(DeserializationException.class, ValidationException.class);
    return handler;
}
```
- Deserialization: `ErrorHandlingDeserializer` wrapping the real deserializer, otherwise the poison pill puts the consumer in a loop.
- Commit: let the container commit after the listener (`AckMode.BATCH`/`RECORD`, default) or `MANUAL` with `ack.acknowledge()` **after** the effect is committed. `enable-auto-commit: true` commits by time, regardless of the effect.
- Ordering: partition key = aggregate id (`kafkaTemplate.send(topic, orderId, event)`).
- Producer: `acks=all` and `enable.idempotence=true` (default in Kafka 3.x clients) avoid duplicates **in the broker** from producer retries — they do not avoid duplicates in the consumer.

**Idempotent consumer (inbox)** — complete model in `templates/patterns/inbox/`:
```java
@KafkaListener(topics = "payments")
@Transactional
public void on(PaymentApproved e) {
    if (inbox.register(e.eventId()) == 0) return;     // insert ... on conflict do nothing; 0 = already processed
    accounts.credit(e.accountId(), e.amount());       // same commit as the record
}
```

## 5. Outbox

Model in `templates/patterns/outbox/` (DDL + relay). Essence:
```java
@Transactional
public Order create(NewOrder cmd) {
    var order = orders.save(Order.from(cmd));
    outbox.save(OutboxEvent.of("order", order.getId(), "OrderCreated", json(order)));
    return order;                                      // no kafkaTemplate.send here
}
```
Relay: `@Scheduled` reading `select … from outbox where published_at is null order by id limit 100 for update skip locked`, publishes with the aggregate's key, sets `published_at`. With several instances, `skip locked` avoids publishing twice (the consumer still needs to be idempotent). Alternatives: Debezium (CDC) with the outbox event router; Spring Modulith (`spring-modulith-events-*`), which persists the publication record.

### 5.1 Saga (several remote effects)

Model in `templates/patterns/saga/` (DDL, `SagaDefinition`, `SagaOrchestrator`, `OrderSagaExample`). Requires Postgres, `@EnableScheduling`, Java 17+. Before using it, make the per-step decision in `faults/consistency.md`: many flows do not need a saga.
```java
@Transactional                                          // endpoint (responds 202) or listener
public void receive(OrderReceived e) {
    if (inbox.register(..., e.eventId(), ...) == 0) return;    // listener only
    orders.insert(e.orderId(), "PROCESSING");
    sagas.start("order", e.orderId(), json(e));         // same commit; no remote call here
}

new SagaDefinition("order", Duration.ofMinutes(10), List.of(
    step("stock",    COMPENSABLE,        ctx -> reserve(ctx.key()),  ctx -> cancelReservation(ctx.key())),
    step("payment",  POINT_OF_NO_RETURN, ctx -> charge(ctx.key()),   ctx -> refund(ctx.key())),
    step("delivery", RETRIABLE,          ctx -> schedule(ctx.key()), ctx -> { })));
```
- `ctx.key()` = `sagaId:step`, stable across attempts. The destination must honor it; if it does not accept an Idempotency-Key, query by the business id before repeating.
- `PermanentRejection` (business 4xx) compensates; any other exception retries with backoff.
- `MAX_ATTEMPTS` × backoff must cover the outage you want to withstand (20 ≈ 45 min); up to the point of no return, the saga's `deadline` also applies. Whichever ends first decides.
- HTTP timeout of a step < `LEASE`. Turn off `@Retry` on the client used by the saga: the saga is the one that retries (a single layer).
- The endpoint's contract changes from a synchronous 201 to 202 + a status query: **agree on it with the API's consumers beforehand**.
- Alert on `INTERVENTION` > 0 and on a saga past its deadline; `resume(id)` after resolving the cause.
- Test each step failing, the lost response, the crash before writing `COMPLETED`, the compensation failing and two workers at the same time. Assert the number of effects per key at the destination, not only the saga's status.

## 6. Idempotency key (API)

Model in `templates/patterns/idempotency/`. Flow:
1. `Idempotency-Key` mandatory on a POST with an effect (400 if absent, if that is the policy).
2. `insert into idempotency_key(key, request_hash, status) values (?, ?, 'IN_PROGRESS')` — **the unique constraint is the lock**, not an `exists` beforehand.
3. Conflict on the key: same hash + `DONE` → returns the stored response; same hash + `IN_PROGRESS` → 409 (try later); different hash → 422.
4. Runs the effect, writes `status = DONE`, `response_status`, `response_body` — ideally in the same transaction as the effect.
5. TTL (e.g. 24 h) with periodic cleanup.
Complement it with a business unique constraint (e.g. `unique(order_id)` on `charge`).

## 7. Concurrency in the database

```java
@Entity class Stock { @Id Long id; int quantity; @Version long version; }

@Retryable(retryFor = ObjectOptimisticLockingFailureException.class, maxAttempts = 3, backoff = @Backoff(delay = 20, random = true))
@Transactional
public void reserve(long id, int qty) {
    var e = repo.findById(id).orElseThrow();
    if (e.getQuantity() < qty) throw new InsufficientStock();
    e.setQuantity(e.getQuantity() - qty);               // @Version detects the race on flush
}

// or atomic, without reading first:
@Modifying
@Query("update Stock e set e.quantity = e.quantity - :qty where e.id = :id and e.quantity >= :qty")
int reserveAtomically(long id, int qty);                 // 0 rows = insufficient
```
Deadlock/serialization failure (`CannotAcquireLockException`, SQLState `40001`/`40P01`): retry of the **whole transaction** (annotation outside `@Transactional`), with a short backoff.

### 7.1 Scheduled job on several instances

Every instance runs every `@Scheduled`. Choice and reasons: `faults/coordination.md`; complete code: `templates/patterns/scheduled-job/`.

```sql
-- 1. the work divides into rows (default): each instance claims different ones, in one short statement
update invoice set claim_token = :token, lease_until = now() + interval '60 seconds'
 where id in (select id from invoice where status = 'DUE' and (lease_until is null or lease_until < now())
               order by id limit 20 for update skip locked)
returning id, amount;
-- before each charge, renew: the lease covers one charge, not the batch. 0 rows = it has another owner, skip it
update invoice set lease_until = now() + interval '60 seconds', attempts = attempts + 1 where id = :id and claim_token = :token and status = 'DUE';
-- charge outside the transaction, with Idempotency-Key "invoice-<id>"; record only if the row is still yours
update invoice set status = 'PAID' where id = :id and claim_token = :token and status = 'DUE';
```
```java
// 2. one block, repeating it is harmless: ShedLock with usingDbTime(). One owner only until lockAtMostFor
@Scheduled(cron = "0 0 2 * * *")
@SchedulerLock(name = "report", lockAtMostFor = "30m", lockAtLeastFor = "1m")
```
3. One block, and a late owner would overwrite the result: `job_lease` table with a token that grows, checked in the same transaction as each write.

## 8. Lifecycle

```yaml
server.shutdown: graceful
spring.lifecycle.timeout-per-shutdown-phase: 20s
management:
  endpoint.health.probes.enabled: true                 # automatic on Kubernetes
  endpoint.health.group:
    liveness.include: livenessState                    # never db/redis/kafka
    readiness.include: readinessState,db               # an essential dependency may take it out of the load balancer
```
Kubernetes: `terminationGracePeriodSeconds` > `timeout-per-shutdown-phase` + `preStop` (`sleep 5–10` for the endpoint to leave the Service before it stops accepting connections); `startupProbe` for apps that are slow to start; `PodDisruptionBudget`.
Kafka consumers stop on context shutdown and commit what they completed; an effect in progress + kill = redelivery → idempotency.

## 9. `chaos` profile

`templates/application-chaos.yaml`: dependency URLs pointing to Toxiproxy and Chaos Monkey that can be enabled through Actuator. Run the app with `--spring.profiles.active=chaos` (or `SPRING_PROFILES_ACTIVE=chaos` in compose). Never activate it in production; keep the Chaos Monkey dependency in a Maven/Gradle profile if the team prefers not to package it.

## 10. Tests that reproduce the failure

Use the cheapest level that still proves the failure:

| Level | What runs | Proves | Does not prove |
|---|---|---|---|
| **Component** — `templates/tests/FlowStepFailureTest.java`, seconds, no Docker | the class that runs the steps, with in-memory fakes; the HTTP client with `MockRestServiceServer` | swallowed error, error or nothing inside a 200, order of the steps | transaction, commit, redelivery, driver |
| **Integration** — `templates/tests/FlowStepFailureIT.java`, Testcontainers | the app, Kafka, the databases, Redis, WireMock, Toxiproxy | error in one step with real redelivery, rollback that covers one database, error on the commit, lost response, dead letter topic, duplicate | death of the process |
| **Docker** — `resilience/test.sh --flow` | the whole environment | crash and deploy midway, long outage | — |

- **`@KnownFailure`** (`templates/tests/KnownFailure.java`): documents a proven failure that is not fixed yet. While the assertion fails, the test shows up as skipped, with the reason; when it passes, it fails until the mark is removed; an error that is not an assertion always fails. Run it once without the mark, to see it fail for the right reason. Never mark the test without a failure.
- **Prove that the failure hit the step** before checking the effects, and not through an assertion: a failure that was not injected would look like a known failure.
- **Names and plugins:** `*Test` runs in Surefire (`mvn test`), `*IT` in Failsafe (`mvn verify`). Without the `maven-failsafe-plugin` in the pom (or a suite of its own in Gradle), the ITs **never run** and nobody notices. Spring Boot's parent configures the goals; declaring the plugin is enough.
- **Dependencies:** `awaitility` and `org.testcontainers:{junit-jupiter,kafka,postgresql,toxiproxy}`. `org.testcontainers.kafka.KafkaContainer`, for the `apache/kafka` image, needs 1.20 or later, and image `3.9.0` does not start with it (`advertised.listeners cannot use … 0.0.0.0`; 3.8.1 and 4.4.0 do): with an older Spring Boot, raise the `testcontainers.version` property. In 2.x the artifacts are called `testcontainers-kafka` and so on, and the container classes change package.
- **Network/dependency failure:** `templates/FaultInjectionIT.java` (Toxiproxy + WireMock + Postgres through Testcontainers).
- **Concurrency/duplication:** N threads firing the same operation at the same time, released by a `CountDownLatch`, and an assertion on the **invariant** (count in the database), not on the status:
```java
var start = new CountDownLatch(1);
var pool = Executors.newFixedThreadPool(20);
var futures = IntStream.range(0, 20).mapToObj(i -> pool.submit(() -> {
    start.await();
    return rest.postForEntity("/payments", req(headers("Idempotency-Key", "k-1")), String.class).getStatusCode();
})).toList();
start.countDown();
for (var f : futures) f.get(10, SECONDS);
assertThat(jdbc.queryForObject("select count(*) from charge where order_id = 'p-1'", Integer.class)).isEqualTo(1);
```
- **Duplicate Kafka message:** publish the same event twice (same `eventId`) and wait (`Awaitility`) for the effect to have been applied once.
