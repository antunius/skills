---
name: resilience
description: Injects real failures into Java/Spring services (Toxiproxy, WireMock, Chaos Monkey, Docker, Testcontainers) and fixes them with the right microservice pattern — timeout, retry with backoff, circuit breaker, bulkhead, fallback, idempotency key, inbox, outbox, saga, optimistic lock, graceful shutdown, load shedding — proving it with a before/after experiment. Use whenever the user asks "what if this API/database/Kafka/Redis goes down or gets slow?" or "what if one step of the endpoint/consumer fails midway?", mentions resilience, chaos engineering, gameday, cascading failure, Resilience4j, Hystrix, rate limit, idempotency, double click, duplicate charge or message, out of order, DLQ/DLT, consumer lag, dual write, partial flow, compensation, race condition, oversell, liveness/readiness, wants to reproduce an incident, or asks why its audit missed one. Not for logic bugs without failure/concurrency, telemetry or postmortems (use observability), or load testing.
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

## Default flow

A generic request ("what if X fails?") follows the full cycle:

1. **Discover** — stack, clients, dependencies, patterns already applied (see "Stack detection"). Do not ask what the repo answers.
2. **Focused audit** — `scripts/scan_risks.py` + reading the code on X's path; failure point × protection matrix.
3. **Design the experiment** — the 9-step loop in `references/experiments.md`: steady state → hypothesis → variable (the failure from the catalog) → blast radius → abort → run → analyze → act → document. Declare the **business invariants**.
4. **Go/no-go** — steady state measured and within normal, falsifiable hypothesis, numeric abort, environment within the maturity level.
5. **Inject (before)** — `scripts/chaos.py scenario run`; record the symptom.
6. **Fix** — pattern from `references/faults/<domain>.md`, checking the "common mistake when applying it"; code according to `references/java-spring.md`; integration test that reproduces the failure.
7. **Verify (after)** — same scenario, before/after table.
8. **Done when** — result recorded against the hypothesis; each weakness fixed or with a ticket and an owner; the scenario became a recurring test (IT in CI or versioned scenario) or was retired with a reason.

If the app is not running or has no Docker, assemble the environment: `references/environment.md`. If it still cannot be brought up (no Docker on the machine, daemon off, a build that needs access you do not have), deliver the experiment and the integration test ready to run and **say explicitly what was not executed**.

### Flow with several external effects

Applies to an endpoint, listener or job that changes two or more systems, in any mode, **even when the request is only a question** ("why was it charged twice?", "is the inbox broken?"). The cause is usually easy to see; what people get wrong is the fix. Before proposing or writing any fix:

1. Read `references/faults/consistency.md`: "Failure in the middle of a flow across services", "Unknown result and failing compensation" and "Other long-flow scenarios".
2. Build the per-step table and include it in the answer: step · type (compensable, point of no return, retriable, accessory) · idempotent key · what happens if it is refused for good · what happens if it times out or the app goes down right after.
3. Start from `templates/patterns/saga/` and adapt it. If you choose something simpler (a state machine in the table itself, for example), say why and show that it meets the done list of `fix` mode.

## Stack detection

| Clue in the repo | What it means |
|---|---|
| `resilience4j-spring-boot3`, `@CircuitBreaker`, `resilience4j.*` in the yaml | Resilience4j: adjust existing instances and annotations |
| `spring-retry`, `@Retryable`, `@EnableRetry` | Spring Retry |
| `spring-cloud-starter-netflix-hystrix`, `@HystrixCommand` | Legacy Hystrix (EOL): fix in place; migration only if asked |
| `RestTemplate`, `RestClient`, `WebClient`, `@FeignClient` | HTTP client: where to configure the timeout (`java-spring.md` §2) |
| `spring-kafka`, `@KafkaListener`, `KafkaTemplate` | messaging: idempotency, error handler, DLT, commit |
| `spring-boot-starter-data-jpa`, `@Entity`, `HikariCP` | database: pool, timeouts, `@Version` |
| `spring-boot-starter-data-redis`, `RedisTemplate`, `@Cacheable` | cache |
| `chaos-monkey-spring-boot` | in-app injector already available |
| `testcontainers`, `wiremock` in the pom/gradle | it can be proven in an integration test |
| `docker-compose*.yml`, `k8s/`, `helm/` | where to run the experiment; probes and shutdown |

## Modes

### `audit`
- **Typical requests:** "is our service resilient?", "what happens if X goes down?", "review this project's resilience".
- **"Why did the audit not catch this?"**, or a failure of this kind that **reached production** (duplicate charge, lost event, oversell): follow `references/missed-failures.md` first. It says why the audit was silent, before any code changes, and then goes to `inject`, `fix` and `verify` for the regression test.
- **Steps:** `python scripts/scan_risks.py <repo> --format markdown` `--flows` (the long flows, step by step) and `--failure-points` (**every external call, read or write**: what was already done and who finds out if it fails) → read each finding and each failure point in the code (the heuristic makes mistakes) → severity of each failure point by the rule below → failure point × protection matrix (`templates/audit-report.md`) covering HTTP, database, messaging, consistency, business rules, cache, lifecycle, overload, network/config → prioritize by business impact × probability.
- **Read:** `references/patterns.md`, `references/faults/*.md` for the domains present; `references/environment.md` to run.
- **Every external call is a potential failure,** and the inventory is where it gets an answer. For each one say what happens if it fails, and mark it **essential** (money, stock, order, legal document, or what the user names) or **accessory**; if you cannot tell, essential. The first row that matches gives the severity, so two audits agree:

  | Severity | When |
  |---|---|
  | critical | essential write whose failure is silent, **or** that leaves an essential effect applied with nobody to complete or undo it |
  | high | essential write that fails visibly but may repeat or stay partial · essential read whose failure becomes an empty or default value used in a decision · essential call without a timeout |
  | medium | fails visibly and nothing was applied · accessory call that takes the flow down |
  | low | accessory call whose failure is isolated |

  A failure point is not a finding by itself: medium and low ones stay in the table without a fix proposed for each. Calls marked `possible`, with result `unknown` or with no entry point are open questions: answer them in the code or list them under "Not verified".
- **After the report, prove every critical and high risk and every step of the long flows** (listener, endpoint or job with 2 or more writes in separate commits; it does not matter whether they are HTTP calls, databases, cache, files or e-mail):
  1. **Confirm once.** If the request already includes testing ("assess and test", "run a chaos test"), go ahead. Otherwise show the critical and high risks grouped by scenario (one `db-down` may prove several), the flows with their number of steps, and an estimated duration; let the user cut the list, and ask whether you may bring the app up in local Docker and run the experiments, saying what will be created in `resilience/`. If they decline or no answer is possible (non-interactive run), deliver the report with the scenarios filled in.
  2. **Bring the environment up** with `references/environment.md`. A project without a Dockerfile is no obstacle: generate `resilience/Dockerfile.chaos` and the `docker-compose.app.yaml` overlay. The app's code does not change and the app has no way out to the internet.
  3. **Leave scripts ready and run through them.** Copy `templates/local/` and the runner to `resilience/` (`references/environment.md` §3) and run the scenarios with `resilience/test.sh`: this way the next run does not depend on this skill. A risk that cannot be proven like this, and every medium or low one left out, is marked as not tested, with the reason.
  4. **Make every step of each long flow fail, not a sample.** Confirm the `--flows` inventory in the code, write `resilience/flows/<flow>.yaml` from `templates/flows/` with all the steps in order and run `resilience/test.sh --flow <flow>`. A step that cannot be tested keeps its line with `skip: <reason>` and goes to the report as an open item: it never disappears. Several flows: start with the one that moves money or stock and say which ones are left.
  5. **Update `audit.md`** with the result: proven, held or not tested. Reprioritize by the numbers; `SILENT SUCCESS` goes above a visible error.
  6. **Offer to turn each proven failure into a test** in `src/test`, marked `@KnownFailure` (`templates/tests/`, levels in `references/java-spring.md` §10). The test describes the right behavior, so it documents the failure without breaking the build, and it asks to have the mark removed once the failure is fixed. Write them if the request already asks for tests.
  7. **Tear the environment down** and offer the `fix` for the proven ones. `audit` does not fix code without being asked.
- **Deliverable:** `resilience/audit.md`; if it ran, also scenarios and reports as in `inject`.
- **Multi-step flows** ("what if step 7 of 10 fails?"): for each long flow, fill in the template's per-step table (failure injected and result included) and go through "Several databases in the same consumer" and "Other long-flow scenarios" in `references/faults/consistency.md`. `--flows` lists the steps in order, with the store and the transaction of each one, including Spring events and lists of handlers. It does not follow reflective calls nor warns that `@Async` work outlives the message's commit: read the code.
- **Checklist:** [ ] every external call of `--failure-points` in the report, with what happens if it fails and its severity · [ ] every multi-step flow with an owner for each failure · [ ] each finding confirmed in the code · [ ] business invariants listed · [ ] every critical and high risk with an experiment scenario · [ ] each of them executed, or with the reason why not · [ ] steps tested/total stated for each long flow, with the reason for each step left out · [ ] each proven failure with a test, or offered, or with the reason why there is none · [ ] `up.sh`, `test.sh`, `down.sh` and `README.md` in the project, tested · [ ] environment torn down.

### `inject`
- **Typical requests:** "simulate the database going down", "I want to see what happens with slow shipping", "test a duplicate message", "reproduce the incident".
- **Reproducing something that happened:** start from what triggered it, and confirm that the symptom of the scenario is the one seen in production. If it is different, the hypothesis is wrong.
- **Steps:** choose the failure in the catalog → choose the injector (`references/injectors.md`) → copy `templates/docker-compose.chaos.yaml` and the scenario from `templates/scenarios/` → fill in hypothesis, steady state, abort and invariants → `python scripts/chaos.py scenario validate` → go/no-go → `scenario run`.
- **Deliverable:** `resilience/experiments/YYYY-MM-DD-<target>.md` (`templates/experiment-report.md`) + the scenario in `resilience/scenarios/`.
- **Checklist:** [ ] falsifiable hypothesis · [ ] numeric abort · [ ] invariants declared · [ ] failure undone at the end (the script guarantees it; check).

### `fix`
- **Typical requests:** "how do I fix this?", "apply a circuit breaker", "avoid duplicate charges".
- **Steps:** symptom from the experiment → pattern in `references/faults/<domain>.md` → "when NOT to use" in `references/patterns.md` → implement with `references/java-spring.md` and `templates/patterns/` → integration test (`templates/FaultInjectionIT.java`) that fails before and passes after.
- **Cycle for a failure proven in Docker,** one at a time:
  1. write the test in the cheapest level that still proves it (`references/java-spring.md` §10) and run it **without** the mark: it has to fail for the same reason seen in Docker. If it passes, the test is wrong;
  2. fix. Steps that can simply be repeated: `templates/patterns/idempotent-steps/`. Steps that may be refused after another one that has to be undone: `templates/patterns/saga/`;
  3. remove `@KnownFailure` if it was there; the test now passes, and the ones without a failure still pass;
  4. repeat the same scenario in Docker (`verify`) and update the table in `audit.md`. Never loosen an assertion to make it pass: what is still failing stays marked, with the reason.
- **Done, in a flow with several external effects** (with or without the template):
  - every call that may repeat **sends** a stable key per step; "the partner should deduplicate by id" is a question to ask, not a protection;
  - the listener only writes inbox + initial state; the remote calls run outside it and outside a transaction;
  - the listener's retry window covers the outage the business wants to survive: `FixedBackOff(1000, 2)` gives up after 2 s, and an ordinary restart of a partner sends the orders to the DLT. Once the steps can be repeated, widen it (`KafkaErrorHandlerExample.java`), or say the current window in seconds and ask;
  - a permanent refusal has a destination at **every** step: compensate the previous ones, or be unable to happen after the point of no return. Nothing retries forever;
  - attempts are limited, and whatever exhausts them becomes a visible state with an alert;
  - an accessory step (e-mail, push) neither blocks nor takes down the flow;
  - there is a written test that fails a middle step and checks the effects at the destination. If there is no way to run it, deliver the test anyway and say that it was not run.
- **Checklist:** [ ] pattern chosen by symptom, not by fashion · [ ] common mistake avoided · [ ] time budget closed · [ ] metrics exposed · [ ] test reproduces the failure.

### `verify`
- **Steps:** same scenario, same load, after the fix; fill in the before/after table; all invariants green. If it does not pass, go back to `fix` — do not loosen the assertion. A failure that already happened in production stays covered by a regression test in the CI.

### `gameday`
- **Typical requests:** "I want to run a gameday", "train the team for incidents".
- **Steps:** `templates/gameday.md`: goal, scenarios from the catalog (from the simplest to the broadest), roles (facilitator, executor, observer, abort owner), window, communication, debrief with findings → tickets. Maturity level from `templates/maturity.md`.

## Reference map

| Situation | Read |
|---|---|
| Experiment method, go/no-go, maturity, anti-patterns | `references/experiments.md` |
| Failure that reached production without the audit pointing it out | `references/missed-failures.md` |
| Choosing and using the injector | `references/injectors.md` |
| Bringing the app up in Docker (with or without a Dockerfile), isolation, smoke test, shutdown | `references/environment.md` |
| Pattern index: when to use, when NOT to use, anti-pattern | `references/patterns.md` |
| External API/HTTP slow, down, 5xx, 429, contract | `references/faults/http-dependency.md` |
| Slow database, exhausted pool, deadlock, failover | `references/faults/database.md` |
| Kafka/queue: duplicates, ordering, poison, lag, broker down | `references/faults/messaging.md` |
| Dual write, saga, multi-step endpoint/listener, partial batch, remote call in a transaction | `references/faults/consistency.md` |
| API idempotency, duplicate request, concurrency, invariants | `references/faults/business-rules.md` |
| Redis/cache down, stampede, stale | `references/faults/cache.md` |
| Dead pod, deploy, OOM, shutdown, probes | `references/faults/instance-lifecycle.md` |
| Spike, retry storm, cascade | `references/faults/overload.md` |
| Partition, DNS, TLS, missing config, clock | `references/faults/network-infra.md` |
| Spring code: Resilience4j, timeouts, Kafka, outbox, probes | `references/java-spring.md` |

## Where to save

Templates in `templates/` are models: copy them to the project and fill them in, never edit the template.

1. If the project already has an operations/chaos testing folder (`chaos/`, `resilience/`, `ops/`, `deploy/`), use it.
2. Otherwise, create `resilience/` at the root:
   ```
   resilience/
   ├── README.md   up.sh   test.sh   down.sh   .gitignore   # bring up, test, tear down
   ├── bin/chaos.py   bin/flow_plan.py   bin/res_yaml.py      # runner copied from the skill
   ├── audit.md
   ├── docker-compose.chaos.yaml   toxiproxy.json   wiremock/mappings/
   ├── docker-compose.app.yaml     Dockerfile.chaos (+ .dockerignore)   seed.sql
   ├── scenarios/<fault>.yaml      # input of chaos.py, versioned
   ├── flows/<flow>.yaml           # long flow, step by step; generates scenarios/<flow>/
   ├── experiments/YYYY-MM-DD-<target>.md
   └── gamedays/YYYY-MM-DD.md
   ```
3. Fix code and integration tests go in the code's normal place (`src/main`, `src/test`), following the project's packages. `application-chaos.yaml` goes in `src/main/resources` or `src/test/resources`.

## Templates and scripts

| File in `templates/` | Becomes, in the project | When |
|---|---|---|
| `audit-report.md` | `resilience/audit.md` | `audit` |
| `docker-compose.chaos.yaml`, `toxiproxy.json`, `wiremock/mappings/*` | `resilience/` | `inject`, `verify` |
| `local/*` (`gitignore` becomes `.gitignore`) | `resilience/` | whenever you assemble the environment |
| `docker-compose.app.yaml` | `resilience/` | bring the app up in compose, isolated from the internet |
| `Dockerfile.chaos`, `Dockerfile.chaos.dockerignore` | `resilience/` | project without a Dockerfile that compiles on its own |
| `application-chaos.yaml` | `src/main/resources/application-chaos.yaml` | point the app to the proxy, Chaos Monkey |
| `scenarios/*.yaml` | `resilience/scenarios/` | `inject`, `verify` |
| `flows/*.yaml` | `resilience/flows/` | flow with several steps: one failure per step |
| `experiment-report.md` | `resilience/experiments/YYYY-MM-DD-<target>.md` | every experiment |
| `resilience4j.application.yaml` | merge into `application.yaml` | `fix` with Resilience4j |
| `tests/*` (`KnownFailure`, `FlowStepFailureTest`, `FlowStepFailureIT`) | `src/test/java/...` | failure of a step in a long flow, found in Docker |
| `patterns/*` (idempotency, idempotent steps, inbox, outbox, saga) | `src/main/...` + SQL migration | `fix` for business rules/consistency |
| `FaultInjectionIT.java` | `src/test/java/...` | every `fix` |
| `skill-gap.md` | `resilience/experiments/YYYY-MM-DD-<name>.skill-gap.md` | a rule of the skill failed or does not exist for a failure that reached production |
| `gameday.md`, `maturity.md` | `resilience/gamedays/` | `gameday` |

Scripts (Python 3.9+ standard library only; they use PyYAML if installed). Common contract: `--format text|json|markdown`, `--output FILE`, exit **0** ok, **1** findings/hypothesis refuted, **2** invalid input or no-go.

- `python scripts/scan_risks.py <repo>` — heuristic scan of Java/Kotlin and `application*.{yml,yaml,properties}`: clients without a timeout, retry without idempotency, dual write, several remote effects without a saga, writes to several databases/stores in one flow, remote write in a transaction or loop, swallowed error, failure result nobody checks, error lost in the background, listener without dedupe/DLT, commit before the effect, check-then-act, read-modify-write without `@Version`, POST without an idempotency key, liveness with a dependency, missing graceful shutdown, Redis/Hikari without a timeout. `--fail-on high|medium|low`. `--flows` prints, instead of the findings, the inventory of listeners, write endpoints and jobs with two or more writes, step by step. `--failure-points` prints every external call, read or write, reached from each endpoint, listener, job or startup hook, with what was already done, who finds out if it fails and the timeout; calls with no entry point are listed apart. It does not follow reflection, aspects or code inside libraries. Every finding is a hypothesis: confirm it in the code.
- `python scripts/chaos.py scenario validate <scenario.yaml>` — checks hypothesis, abort, invariants and maturity without touching anything.
- `python scripts/chaos.py scenario run <scenario.yaml>` — baseline (steady state) → go/no-go → injects (Toxiproxy, WireMock, Docker, Chaos Monkey, Kafka through kcat/docker, command) → concurrent load with automatic abort → **undoes everything** (`finally`) → checks assertions and invariants. `--dry-run` shows the plan. Asynchronous flow (202 + worker): `hold_after_load_s` keeps the fault after the load, and `timeout_s` on a `command` invariant allows waiting more than 60 s. A target outside localhost requires `maturity: L3+` and `--allow-remote` — **only pass this flag with explicit confirmation from the user**.
- `python scripts/chaos.py flow validate|expand <flow.yaml>` — turns the description of a long flow into one scenario per step and failure, plus crash, duplicate, commit error and long outage (`--level full` for more). Refuses a step without a failure or a `skip: <reason>`. Verdicts include `SILENT SUCCESS`: an effect is missing and nothing shows it (`references/injectors.md` §9).
- `python scripts/chaos.py toxic list|add|remove|reset` — manual control of Toxiproxy.
- Tests: `python3 -m unittest discover -s scripts/tests`.

## Final answer format

- What was breaking and why (observed symptom, with numbers from the "before" experiment).
- Pattern applied and why that one and not another (including what was discarded).
- Files created or changed (paths).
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
