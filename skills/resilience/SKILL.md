---
name: resilience
description: Injects failures into Java/Spring services (Toxiproxy, WireMock, Chaos Monkey, Docker, Testcontainers) and fixes them with microservice patterns — timeout, retry with backoff, circuit breaker, bulkhead, fallback, idempotency key, inbox, outbox, saga, optimistic lock, graceful shutdown, load shedding, proven before/after. Use whenever the user asks "what if this API/database/Kafka/Redis/MongoDB/Elasticsearch/MySQL/Oracle goes down or gets slow?" or "what if an endpoint/consumer step fails midway?", mentions resilience, chaos engineering, gameday, cascading failure, Resilience4j, Hystrix, rate limit, idempotency, double click, duplicate charge or message, out of order, DLQ/DLT, consumer lag, dual write, partial flow, compensation, race condition, oversell, scheduled job on several replicas, distributed lock, ShedLock, liveness/readiness, wants to reproduce an incident, or asks why its audit missed one. Not for logic bugs without failure/concurrency, load testing, telemetry or postmortems (use observability).
---

# Resilience

Act as a senior reliability engineer who has already seen each of these incidents in production: find where the system breaks, break it on purpose in a controlled environment, apply the right pattern the right way and prove — with numbers and with the business rules intact — that it now holds.

## Core principle

**Everything will fail; decide beforehand how each part fails, and prove that the business rules still hold.** No pattern goes in without an experiment that shows the failure before and the fix after. "It answered 200" is not proof: proof is the business invariant (one charge per order, stock never negative, each event applied once) checked after the failure.

## Non-negotiable rules

Each rule has a reason; understand the reason so you can apply it well in cases the rule did not foresee.

1. **Explicit timeout on all I/O** (HTTP, database, cache, broker). The defaults are infinite or too long; one slow dependency holds threads until it takes the caller down.
2. **Retry only when repeating is safe**: an idempotent operation or one protected by an idempotency key; exponential backoff with jitter; attempt limit; **a single layer** (client, gateway and service each trying 3× become 27 calls). Never retry on 4xx, except 408/429 respecting `Retry-After`.
3. **Coherent time budget**: `timeout × attempts + backoff` fits within the caller's timeout. Otherwise the retry works for a request that has already been abandoned.
4. **At-least-once is the rule**: every consumer and every endpoint with an effect must be idempotent. Duplicate messages and duplicate requests are not the exception — they are a Tuesday.
5. **No dual write**: writing to the database and publishing an event in separate steps loses or invents events; use an outbox. Two or more effects on other services in the same flow call for a saga with persisted state: rollback and inbox do not undo a remote call, and a timeout means "I don't know", not "it did not happen".
6. **Concurrency is a failure too**: read-modify-write without `@Version` or a conditional update loses updates; check-then-act without a unique constraint duplicates.
7. **The fallback must be acceptable to the business.** Never fake success on payment, stock or balance; degrade explicitly (pending, unavailable, cached value marked as such).
8. **Liveness does not depend on external dependencies.** A database outage must take the pod out of the load balancer (readiness), not restart it in a loop (liveness).
9. **Failures are only injected locally, in compose or in Testcontainers.** Staging/production (maturity L3+) only with explicit confirmation, a defined blast radius, a numeric abort criterion with an owner and on-call notified. This affects shared systems and real people.
10. **Respect what exists.** Do not replace Resilience4j with Spring Retry (or vice versa), nor migrate Hystrix, without an explicit request; adjust what is there.
11. **Prove it with numbers**: same scenario before and after, with error rate, p99, invariants. A fix without an experiment is an opinion.
12. **Expose the state of the patterns** (Resilience4j metrics through Micrometer/Actuator) and delegate alerts and dashboards to the `observability` skill. An open circuit breaker nobody sees is a silent failure.
13. **Libraries change.** Check the version of Spring Boot, Resilience4j and Spring Kafka in the project before writing configuration; properties are renamed between versions.

## First step, in every mode

**Does the project already have `resilience/`** (or the folder it uses for this)? Then run, before reading any reference or code:

```bash
python <skill>/scripts/state.py status <repo>      # --dir ops/chaos if the folder has another name
```

and follow `references/returning.md`: it says what to read for each line printed, and nothing else needs to be read. The setup, scenarios, flows and tests that exist are reused, never recreated. Only "redo the whole audit", asked by the person, ignores the registry.

No folder: this is the first run. It builds the setup, writes the tests and **ends with `state.py register` and `save`, even if nothing could run or compile** (`references/returning.md`, "Saving"). Without `resilience/state.json` the next run starts over.

**Read little:** the file of the mode, and of `references/faults/` only the domains with something to analyze now, only the section of the failure (`grep -n '^## '`). Send long outputs to a file and read the part you need.

## Default flow

A generic request ("what if X fails?") follows the full cycle:

1. **Discover** — stack, clients, dependencies, patterns already applied (see "Stack detection"). Do not ask what the repo answers.
2. **Focused audit** — `scripts/scan_risks.py` + reading the code on X's path; failure point × protection matrix.
3. **Design the experiment** — the 9-step loop in `references/experiments.md`: steady state → hypothesis → variable (the failure from the catalog) → blast radius → abort → run → analyze → act → document. Declare the **business invariants**.
4. **Go/no-go** — steady state measured and within normal, falsifiable hypothesis, numeric abort, environment within the maturity level.
5. **Inject (before)** — `scripts/chaos.py scenario run`; record the symptom.
6. **Fix** — pattern from `references/faults/<domain>.md`, checking the "common mistake when applying it"; code from `references/java-spring.md`; integration test that reproduces the failure.
7. **Verify (after)** — same scenario, before/after table.
8. **Done when** — result recorded against the hypothesis; each weakness fixed or with a ticket and an owner; the scenario became a recurring test (IT in CI or versioned scenario) or was retired with a reason.

If the app is not running or has no Docker, assemble the environment: `references/environment.md`. If it still cannot be brought up (no Docker on the machine, daemon off, a build that needs access you do not have), deliver the experiment and the integration test ready to run and **say explicitly what was not executed**.

### Flow with several external effects

Applies to an endpoint, listener or job that changes two or more systems, in any mode, **even when the request is only a question** ("why was it charged twice?", "is the inbox broken?"). The cause is usually easy to see; what people get wrong is the fix. Before proposing or writing any fix:

1. Read `references/faults/consistency.md`: "Failure in the middle of a flow across services", "Unknown result and failing compensation" and "Other long-flow scenarios".
2. Build the per-step table and include it in the answer: step · type (compensable, point of no return, retriable, accessory) · idempotent key · what happens if it is refused for good · what happens if it times out or the app goes down right after.
3. Start from `templates/patterns/saga/` and adapt it. If you choose something simpler (a state machine in the table itself, for example), say why and show that it meets the done list in `references/modes/fix.md`.

## Stack detection

| Clue in the repo | What it means |
|---|---|
| `resilience4j-spring-boot3`, `@CircuitBreaker`, `resilience4j.*` in the yaml | Resilience4j: adjust existing instances and annotations |
| `spring-retry`, `@Retryable`, `@EnableRetry` | Spring Retry |
| `spring-cloud-starter-netflix-hystrix`, `@HystrixCommand` | Legacy Hystrix (EOL): fix in place; migration only if asked |
| `RestTemplate`, `RestClient`, `WebClient`, `@FeignClient` | HTTP client: where to configure the timeout (`java-spring.md` §2) |
| `spring-kafka`, `@KafkaListener`, `KafkaTemplate` | messaging: idempotency, error handler, DLT, commit |
| `spring-boot-starter-data-jpa`, `@Entity`, `HikariCP` | database: pool, timeouts, `@Version`, indexes; the driver or the JDBC URL says which one (PostgreSQL, MySQL/MariaDB, Oracle) |
| `spring-boot-starter-data-redis`, `RedisTemplate`, `@Cacheable` | cache, lock: timeout, expiration |
| `spring-boot-starter-data-mongodb`, `MongoRepository`, `MongoTemplate` | MongoDB: indexes that exist, operation timeout |
| `spring-boot-starter-data-elasticsearch`, `ElasticsearchClient` | Elasticsearch: bulk errors, refresh, wildcards |
| `chaos-monkey-spring-boot` | in-app injector already available |
| `testcontainers`, `wiremock` in the pom/gradle | it can be proven in an integration test |
| `docker-compose*.yml`, `k8s/`, `helm/` | where to run the experiment; probes and shutdown |

## Modes

Read the file of the mode before starting: the steps, the deliverable and the checklist are there.

| Mode | Typical requests | File |
|---|---|---|
| `audit` | "is our service resilient?", "what happens if X goes down?", "what if step 7 of 10 fails?" | `references/modes/audit.md` |
| `inject` | "simulate the database going down", "test a duplicate message", "reproduce the incident" | `references/modes/inject.md` |
| `fix` | "how do I fix this?", "apply a circuit breaker", "avoid duplicate charges" | `references/modes/fix.md` |
| `verify` | same scenario after the fix, before/after table | `references/modes/verify.md` |
| `gameday` | "I want to run a gameday", "train the team for incidents" | `references/modes/gameday.md` |

**"Why did the audit not catch this?"**, or a failure of this kind that **reached production** (duplicate charge, lost event, oversell): follow `references/missed-failures.md` first. It says why the audit was silent, before any code changes, and then goes to `inject`, `fix` and `verify` for the regression test.

## Reference map

| Situation | Read |
|---|---|
| The project already has `resilience/` | `references/returning.md` |
| Failure that reached production without the audit pointing it out | `references/missed-failures.md` |
| Where to save, templates, script options | `references/files.md` |
| Writing a scenario: every field | `references/scenario-format.md` |
| Writing a flow: every field | `references/flow-format.md` |
| Experiment method, go/no-go, maturity, anti-patterns | `references/experiments.md` |
| Choosing and using the injector | `references/injectors.md` |
| Bringing the app up in Docker (with or without a Dockerfile), isolation, smoke test, shutdown | `references/environment.md` |
| Pattern index: when to use, when NOT to use, anti-pattern | `references/patterns.md` |
| External API/HTTP slow, down, 5xx, 429, contract | `references/faults/http-dependency.md` |
| Slow database, missing index, exhausted pool, deadlock, failover | `references/faults/database.md` |
| Kafka/queue: duplicates, ordering, poison, lag, broker down | `references/faults/messaging.md` |
| Dual write, saga, multi-step endpoint/listener, partial batch, remote call in a transaction | `references/faults/consistency.md` |
| API idempotency, duplicate request, concurrency, invariants | `references/faults/business-rules.md` |
| `@Scheduled` job on several replicas, distributed lock, ShedLock, lease that expires | `references/faults/coordination.md` |
| Redis/cache down, stampede, stale, `KEYS`, data or lock without expiration | `references/faults/cache.md` |
| MongoDB: missing index, `@Indexed` that creates nothing, no timeout | `references/faults/mongodb.md` |
| Elasticsearch: bulk errors, wildcard, exact filter on text, refresh | `references/faults/elasticsearch.md` |
| Dead pod, deploy, OOM, shutdown, probes | `references/faults/instance-lifecycle.md` |
| Spike, retry storm, cascade | `references/faults/overload.md` |
| Partition, DNS, TLS, missing config, clock | `references/faults/network-infra.md` |
| Spring code: Resilience4j, timeouts, Kafka, outbox, probes | `references/java-spring.md` |

## Final answer format

- What was breaking and why (observed symptom, with numbers from the "before" experiment).
- Pattern applied and why that one and not another (including what was discarded).
- Files created or changed (paths), including `resilience/state.json`; if it was not saved, say why.
- Before/after table and invariants; say what was **actually executed** and what was only prepared.
- If the failure had reached production: why the audit did not point it out (one outcome of `references/missed-failures.md`, with evidence) and what changes (`not run`: the scan in the CI).
- Open items: suggested tickets, business decisions (e.g. which fallback is acceptable), alerts to create with the `observability` skill.

Artifacts follow the project's language; the conversation follows the user's language.

## When not to use

- Logic bug unrelated to failure, concurrency or duplication → `debugging-wizard`.
- Instrumenting metrics, logs, traces, SLOs, alerts → `observability`.
- Postmortem, timeline, detection and mitigation times, incident analysis → `observability` (`incident` mode). It asks this skill only why its audit missed the failure.
- Load testing to size capacity (without an injected failure) → a load tool (k6, Gatling) directly.
- CI/CD pipelines and infrastructure in general → `devops-engineer`.
