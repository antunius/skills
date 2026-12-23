# Fault injectors

Choose the injector by the **type** of failure. Network → Toxiproxy; HTTP semantics → WireMock; inside the app → Chaos Monkey; process/container → Docker; message duplication and ordering → publish on purpose; concurrency and duplicate requests → `chaos.py`'s own load.

| Failure | Injector | Type in the scenario (`faults[].type`) |
|---|---|---|
| Latency, timeout, reset, bandwidth, truncated response on any TCP (HTTP, Postgres, Redis, Kafka) | Toxiproxy | `toxic` |
| Dependency down (connection refused) | Toxiproxy (proxy disabled) | `proxy-down` |
| Intermittent 500, 429 + `Retry-After`, truncated JSON, changed contract | WireMock | `wiremock` |
| Latency/exception inside `@Service`/`@Repository`, app kill, memory pressure | Chaos Monkey for Spring Boot | `chaos-monkey` |
| Instance dead, paused (long GC/freeze), SIGTERM under load, memory/CPU limit | Docker | `docker` |
| Duplicate, out-of-order, poisoned message | kcat or `kafka-console-producer` in the container | `kafka-publish` |
| Duplicate request, double click, concurrency on the same resource | `chaos.py` load | `load.idempotency_key`, `load.concurrency` |
| Anything else (database lock, `pg_sleep`, changing config) | shell command with an undo | `command` |

## 1. Toxiproxy

TCP proxy that sits between the service and the dependency. The service points to the proxy (profile `chaos`), and the "toxics" degrade the connection.

```
app ──► toxiproxy:8666 (proxy "shipping") ──► wiremock:8080
app ──► toxiproxy:15432 (proxy "postgres") ──► postgres:5432
```

| Toxic | Attributes | Simulates |
|---|---|---|
| `latency` | `latency` (ms), `jitter` | slow dependency |
| `timeout` | `timeout` (ms; 0 = never responds) | blackhole: open connection, nothing comes back |
| `reset_peer` | `timeout` (ms) | connection reset (RST) |
| `bandwidth` | `rate` (KB/s) | saturated network |
| `slicer` | `average_size`, `size_variation`, `delay` | sliced packets |
| `limit_data` | `bytes` | response cut in the middle |
| `slow_close` | `delay` | slow close |

Each toxic has a `stream` (`downstream` = response, default; `upstream` = request) and `toxicity` (0–1, fraction of the connections affected — use < 1 for intermittent failure).

HTTP API (port 8474): `GET /proxies`, `POST /proxies` (`{name, listen, upstream, enabled}`), `POST /proxies/{p}` (`{enabled:false}` takes it down), `POST /proxies/{p}/toxics`, `DELETE /proxies/{p}/toxics/{t}`, `POST /reset` (removes all toxics and re-enables the proxies). `chaos.py toxic …` wraps this.

**Postgres/Redis/Kafka behind Toxiproxy:** works directly for Postgres and Redis. Kafka announces the brokers' address in the metadata: configure `KAFKA_ADVERTISED_LISTENERS` with the proxy's address, or use Toxiproxy only for Postgres/HTTP and inject Kafka failures with `docker pause/stop` on the broker.

## 2. WireMock

HTTP mock of the external dependency. Stubs in `wiremock/mappings/*.json` (see `templates/wiremock/mappings/`), or created at runtime through `POST /__admin/mappings` (`chaos.py` creates and deletes them by `id`).

- **Intermittent failure**: stateful scenarios (`scenarioName`, `requiredScenarioState`, `newScenarioState`) alternating 500/200, or `"fault": "CONNECTION_RESET_BY_PEER" | "EMPTY_RESPONSE" | "MALFORMED_RESPONSE_CHUNK" | "RANDOM_DATA_THEN_CLOSE"`.
- **Slow**: `"fixedDelayMilliseconds"` or `"delayDistribution": {"type": "lognormal", "median": 800, "sigma": 0.4}` (realistic long tail).
- **429**: `"status": 429, "headers": {"Retry-After": "2"}`.
- **Contract changed**: renamed field, new field, unknown enum — tests the *tolerant reader*.

## 3. Chaos Monkey for Spring Boot

Library `de.codecentric:chaos-monkey-spring-boot` (check the version compatible with the project's Spring Boot). Active **only** in the `chaos` profile (`templates/application-chaos.yaml`).

- Watchers: `controller`, `rest-controller`, `service`, `repository`, `component`, `rest-template`, `web-client`, or specific `beans`.
- Assaults: `latency-active` (+ `latency-range-start/end`), `exceptions-active` (+ exception type), `kill-application-active`, `memory-active`, `cpu-active`; `level` = 1 in every N calls.
- Control through Actuator (`/actuator/chaosmonkey`, `/enable`, `/disable`, `/assaults`). `chaos.py` enables and configures it at the start and disables it in `finally`.
- Useful when the failure is *inside* the service (slow repository, unexpected exception in a service) and not in the network.

## 4. Docker

| Action (`action`) | Simulates | Automatic undo |
|---|---|---|
| `stop` | dependency/instance down (clean shutdown) | `start` |
| `kill` (+ `signal`, default `KILL`) | crash, OOM kill | `start` |
| `signal` with `TERM` | deploy/rolling restart — tests graceful shutdown | `start` if it stopped |
| `pause` | freeze (long GC, frozen VM): open connections, nothing responds | `unpause` |
| `restart` | restart under load | — |
| `limit` (`memory`, `cpus`) | resource pressure | restores `restore_memory`/`restore_cpus` if given |

Use `when: during` + `delay_s` to kill/pause **in the middle** of the load (that is where lost requests and reprocessed messages show up).

## 5. Messaging (Kafka)

No Python dependency for Kafka: `chaos.py` builds the command.
- `via: kcat` → `kcat -b <broker> -t <topic> -K: -P` (install `kcat`).
- `via: docker:<container>` → `docker exec -i <container> kafka-console-producer --bootstrap-server <broker> --topic <topic> --property parse.key=true --property key.separator=:`.
  In the `apache/kafka` image the binary is `/opt/kafka/bin/kafka-console-producer.sh`: set `producer_cmd: /opt/kafka/bin/kafka-console-producer.sh`.
- `repeat: N` publishes each message N times (duplicate); `order: reverse` reverses the order (out of order); a message with an invalid `value` is the poison pill.
- **Real redelivery** (crash before the commit): `docker kill` on the consumer with `when: during`, then `start`; the partition delivers again from the last committed offset.

## 6. Load as an injector (duplication and concurrency)

- `load.idempotency_key: same` → all requests with the same `Idempotency-Key` (double click, client retry). `unique` → one key per request. `none` → no header (shows the problem when the endpoint is not idempotent).
- High `load.concurrency` on the same resource (same `path`/`body`) → lost update, oversell, check-then-act.
- Low `load.client_timeout_s` + `load.retries` → the client gives up and redoes the request while the server is still processing (timeout with success on the server).

## 7. Testcontainers (reproducible integration test)

To turn the scenario into a test in CI (L1): `ToxiproxyContainer`, `PostgreSQLContainer`, `KafkaContainer`, `GenericContainer("redis")`, WireMock (`WireMockContainer` from the `org.wiremock.integrations.testcontainers` module or in-process `WireMockExtension`). Model in `templates/FaultInjectionIT.java`. Check the current coordinates on Maven Central before adding.

## 8. Kubernetes (staging, L3+)

Outside this skill's execution scope, but the mapping helps to take the scenario further:

| Failure | Chaos Mesh | LitmusChaos |
|---|---|---|
| Dead pod | `PodChaos` `pod-kill` | `pod-delete` |
| Network latency/loss | `NetworkChaos` `delay`/`loss` | `pod-network-latency`/`-loss` |
| Partition | `NetworkChaos` `partition` | `pod-network-partition` |
| CPU/memory | `StressChaos` | `pod-cpu-hog`/`pod-memory-hog` |
| HTTP failure | `HTTPChaos` | `pod-http-status-code` |
| Clock | `TimeChaos` | — |
| DNS | `DNSChaos` | `pod-dns-error` |

Same method: hypothesis, abort, blast radius (`selector` + `mode: one`/`fixed-percent`), short duration.
