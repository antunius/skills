# HTTP dependency failures

An external API or another microservice called over HTTP. It is the most common failure and the one that most often takes things down in a cascade: a slow dependency holds Tomcat threads (default 200) until the whole service stops responding, including on routes that do not even use the dependency. All scenarios assume the `chaos` profile pointing the dependency's URL to Toxiproxy (network) or WireMock (HTTP semantics), see `injectors.md` §1–2.

## High latency

**Symptom:** p99 of all routes rises together, not only that of the one calling the dependency; `tomcat_threads_busy_threads` reaches `server.tomcat.threads.max`; the Actuator health is slow or times out; low CPU (threads waiting for I/O).

**How to inject:** Toxiproxy `latency` on the response.
```yaml
faults:
  - type: toxic
    proxy: shipping
    toxic: latency
    attributes: {latency: 3000, jitter: 500}
load: {method: POST, path: /checkout, body: {orderId: p-1}, requests: 300, concurrency: 50, client_timeout_s: 10}
```

**What breaks without protection:** without a read timeout, each request holds a thread for 3 s; with 50 concurrent and 200 threads the pool saturates in seconds and the rest queues in `accept-count`. Routes unrelated to shipping become slow too.

**Correct pattern:** read timeout from the healthy p99 × 2–3 on the client (`java-spring.md` §2) + a bulkhead per dependency smaller than the thread pool (§3) + circuit breaker with `slow-call-duration-threshold` below the timeout, to open on slowness before opening on errors. Fallback only if there is an acceptable degradation (estimated shipping, see `patterns.md` Fallback).
```yaml
resilience4j.circuitbreaker.instances.shipping:
  sliding-window-size: 50
  minimum-number-of-calls: 20
  failure-rate-threshold: 50
  slow-call-duration-threshold: 600ms   # < read timeout of 800 ms
  slow-call-rate-threshold: 50
  wait-duration-in-open-state: 10s
resilience4j.bulkhead.instances.shipping: {max-concurrent-calls: 20, max-wait-duration: 0}
```

**Common mistake when applying it:** using `@TimeLimiter` on a blocking method believing it limits the time (it only applies to `CompletableFuture`; the I/O goes on); connect timeout only; `slow-call-duration-threshold` greater than the read timeout (the call becomes an error before counting as slow, and the slowness CB never triggers).

**How to verify:** `assertions.max_p99_ms` ≤ timeout × attempts + slack; control route (e.g. `GET /products`) with p99 equal to the baseline during the failure; metric `resilience4j_circuitbreaker_state{name="shipping"}` goes to `open`.

## Timeout / blackhole

**Symptom:** like latency, but worse: requests never finish, connections stay `ESTABLISHED` without traffic; with a client without a timeout, threads stuck indefinitely (thread dump full of `SocketInputStream.read`).

**How to inject:** `timeout` toxic with `timeout: 0` (accepts the connection and never responds). For connection refused, `proxy-down`.
```yaml
faults:
  - type: toxic
    proxy: shipping
    toxic: timeout
    attributes: {timeout: 0}
```

**What breaks without protection:** the default `SimpleClientHttpRequestFactory` and `RestTemplate` have no read timeout: the service hangs until restarted. Feign without configuration uses a 60 s read timeout.

**Correct pattern:** explicit connect timeout of 0.5–2 s and read timeout on **every** client (`java-spring.md` §2); the CB opens on `ResourceAccessException` (socket timeout) recorded as a failure.

**Common mistake when applying it:** configuring the timeout on one bean while the code uses another (a stray `new RestTemplate()`, `WebClient.create()`); timeout on the `RestTemplateBuilder` but the client is Feign; trusting the gateway/ingress timeout (it cuts the response, but the service's thread stays stuck).

**How to verify:** no request above `read timeout × maxAttempts + backoff`; `assertions.max_p99_ms` with that budget; after `finally`, p99 returns to the baseline in ≤ `wait-duration-in-open-state` + 1 window.

## Intermittent 5xx

**Symptom:** error rate proportional to the dependency's (or higher, if the failure is amplified); spikes of `HttpServerErrorException` in the log.

**How to inject:** WireMock with a scenario alternating 503 and 200 (two stubs), or the `reset_peer` toxic with `toxicity` < 1 for intermittent connection failure.
```yaml
faults:
  - type: wiremock
    url: http://localhost:8089
    mapping:
      scenarioName: flaky
      requiredScenarioState: Started
      newScenarioState: failed
      request: {method: POST, urlPath: /quotes}
      response: {status: 503}
  - type: wiremock
    url: http://localhost:8089
    mapping:
      scenarioName: flaky
      requiredScenarioState: failed
      newScenarioState: Started
      request: {method: POST, urlPath: /quotes}
      response: {status: 200, jsonBody: {amount: 19.9}}
```

**What breaks without protection:** without retry, 50% of errors for the user in a failure that a second request would solve.

**Correct pattern:** retry with exponential backoff + jitter, 2–3 attempts, only on `HttpServerErrorException`/`ResourceAccessException`, and **only** if the operation is idempotent (GET, idempotent PUT, POST with an idempotency key, see `business-rules.md`). Resilience4j 2.x: `enable-exponential-backoff: true` + `enable-randomized-wait: true` together give randomized exponential backoff.
```yaml
resilience4j.retry.instances.shipping:
  max-attempts: 3                      # includes the first call
  wait-duration: 200ms
  enable-exponential-backoff: true
  exponential-backoff-multiplier: 2
  enable-randomized-wait: true
  retry-exceptions: [org.springframework.web.client.HttpServerErrorException, org.springframework.web.client.ResourceAccessException]
  ignore-exceptions: [org.springframework.web.client.HttpClientErrorException, io.github.resilience4j.circuitbreaker.CallNotPermittedException]
```

**Common mistake when applying it:** retry on a POST with an effect and no idempotency key (duplicate charge); retry also on the gateway and on the client (multiplication, see `overload.md`); empty `retry-exceptions` (retries on NPE and on 400).

**How to verify:** `max_error_rate` ≈ 0 with 50% alternating failure; request count in WireMock (`POST /__admin/requests/count`) ≤ requests × `max-attempts`; business invariant if the operation has an effect.

## 429 Too Many Requests

**Symptom:** errors in bursts when the volume exceeds the provider's quota; gets worse if the retries hit immediately.

**How to inject:** WireMock stub with `Retry-After`.
```yaml
faults:
  - type: wiremock
    url: http://localhost:8089
    mapping: {request: {method: GET, urlPathPattern: /prices/.*}, response: {status: 429, headers: {Retry-After: "2"}}}
```

**What breaks without protection:** a retry without waiting widens the 429 and may lead to the account being blocked; the CB counts 429 as a failure and opens for everyone.

**Correct pattern:** rate limiter **on the client** below the quota (`@RateLimiter`, `limit-for-period`/`limit-refresh-period`); retry on 429 respecting `Retry-After` (Resilience4j does not read the header by itself: use a `RetryConfigCustomizer` with an `intervalBiFunction` that extracts the value from the exception); 429 out of the CB's `record-exceptions`, or counted separately.

**Common mistake when applying it:** a per-instance rate limiter computed with the global quota (3 replicas × quota = 3× the quota); a long rate limiter `timeout-duration`, turning the quota into a thread queue.

**How to verify:** requests received by WireMock per second ≤ quota; no retry before `Retry-After`; the CB stays `closed`.

## Malformed / truncated response

**Symptom:** `HttpMessageNotReadableException`/`RestClientException` with `JsonEOFException` or "Premature EOF"; 500 for the user with a Jackson stack trace.

**How to inject:** `limit_data` cuts the response in the middle; WireMock `fault: MALFORMED_RESPONSE_CHUNK` or an invalid body.
```yaml
faults:
  - type: toxic
    proxy: shipping
    toxic: limit_data
    attributes: {bytes: 120}
```

**What breaks without protection:** the exception leaks as a 500; a retry on a parse error repeats something that will fail again; a generic fallback on `Exception` hides that the provider is sending garbage.

**Correct pattern:** a response truncated by the network (I/O) is transient → retry; a body delivered whole but invalid is permanent → no retry, counts as a CB failure, becomes a handled error (502 to the client) with a log of the body (sanitized). Validate the DTO at the boundary (`@Valid`/explicit check of required fields).

**Common mistake when applying it:** `retry-exceptions: [RestClientException]` (it is a superclass of almost everything, parse included); fallback on `Throwable`.

**How to verify:** status 502/degraded instead of 500; `assertions.expect_status` with the accepted codes; no extra attempt in WireMock for an invalid body.

## Contract changed

**Symptom:** after a provider deploy: a `null` field where it never was, `InvalidFormatException` on an enum, values silently zeroed (renamed field).

**How to inject:** WireMock stub with a renamed field, an extra field and a new enum (`mapping_file` with the new version of the response).
```yaml
faults:
  - type: wiremock
    url: http://localhost:8089
    mapping:
      request: {method: POST, urlPath: /quotes}
      response: {status: 200, jsonBody: {totalAmount: 19.9, serviceLevel: DRONE, deliveryDays: 2, newField: x}}
```

**What breaks without protection:** an unknown enum breaks deserialization (500); a renamed field becomes `null`/0 and the order goes out with free shipping — the worst case, because it raises no error.

**Correct pattern:** tolerant reader: unknown field ignored (Boot default), `spring.jackson.deserialization.read-unknown-enum-values-using-default-value: true` + `@JsonEnumDefaultValue UNKNOWN`; required fields validated explicitly (fail loudly when missing, do not carry on with zero); contract test (Spring Cloud Contract, Pact) in CI on both sides.

**Common mistake when applying it:** `FAIL_ON_UNKNOWN_PROPERTIES=true` "for safety"; tolerating the absence of a required field with a default of 0; a contract test only on the consumer side, without the provider verifying it.

**How to verify:** business invariant on the amount (`select count(*) from orders where shipping is null or shipping = 0` = 0); a missing required field produces an explicit error, not a saved order.

## Summary

| Failure | Injector | Pattern | Common mistake |
|---|---|---|---|
| Latency | toxic `latency` | timeout + bulkhead + CB on slow calls | `@TimeLimiter` in blocking code |
| Blackhole | toxic `timeout` 0 | connect + read timeout on every client | client without the configured bean |
| Intermittent 5xx | WireMock scenario / partial `reset_peer` | retry + backoff + jitter (idempotent) | retry on POST without an idempotency key |
| 429 | WireMock 429 + `Retry-After` | rate limiter on the client + retry respecting `Retry-After` | global quota applied per instance |
| Malformed/truncated | toxic `limit_data`, WireMock fault | retry only on I/O; parse = handled 502 | retry on `RestClientException` |
| Contract changed | WireMock with the new response | tolerant reader + validation + contract test | silent default on a required field |
