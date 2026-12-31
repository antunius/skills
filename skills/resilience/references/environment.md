# Environment: bringing the app up in Docker to test it

Use it when a failure has to be injected and the app is not running, whether or not the project has Docker. The result is the app and its local dependencies in compose, with Toxiproxy in between.

## 1. Choose the path

| Situation | Do |
|---|---|
| The app already runs locally with its dependencies behind Toxiproxy | use it as is; go to §5 |
| The project has a `Dockerfile` that compiles on its own | overlay with `build.dockerfile` pointing to it; do not change it |
| The `Dockerfile` only copies a ready jar (`COPY target/*.jar`) | build the jar with the project's wrapper first, or use `Dockerfile.chaos` |
| No `Dockerfile`, Spring Boot with Maven or the Gradle wrapper | copy `templates/Dockerfile.chaos` and its `.dockerignore` |
| Another stack | write `resilience/Dockerfile.chaos` for it; the overlay still applies. `scan_risks.py` does not cover it: the audit is a manual reading |
| The project already has a compose file | reuse its images, versions and init scripts; do not start or stop the development stack |

Everything created stays in `resilience/`. Do not create a Dockerfile at the root nor change `src/` to bring the environment up: the "before" run measures the code as it is.

## 2. Preflight

```bash
docker info --format '{{.ServerVersion}}'     # failed: daemon off or no Docker
docker compose version
docker ps --format '{{.Names}}\t{{.Ports}}'   # ports 5432, 6379, 8080, 8089, 8474, 8666, 9092, 15432, 16379, 18080
```

- **Daemon off:** ask the user to turn it on. Without Docker, leave the files ready and say that nothing was executed.
- **Port in use:** change the host side of the port in compose and adjust the scenarios. Do not stop a container you did not create.

## 3. Assemble

1. Copy to `resilience/`: `docker-compose.chaos.yaml`, `docker-compose.app.yaml`, `toxiproxy.json`, `topics.txt`, `wiremock/mappings/` and, if needed, `Dockerfile.chaos` with its `.dockerignore`.
2. **Remove the dependencies the project does not use** from both compose files, including in `depends_on`. Replace Postgres with the project's real database (image, upstream port in `toxiproxy.json`, JDBC URL): H2 in place of the real database invalidates lock and pool tests.
3. **Inventory every way out of the app**: URLs in `application*.{yml,yaml,properties}`, `@Value`, `@ConfigurationProperties`, `@FeignClient(url=…)` and hosts fixed in the code. Each one gets a variable in the overlay, a proxy in `toxiproxy.json` and stubs in WireMock:
   - `wiremock/mappings/ok/`: **one healthy stub per operation the app calls** (method + path), loaded on startup. Delete the example ones;
   - `wiremock/mappings/faults/`: failure stubs used by `mapping_file`. A long flow does not need them: `chaos.py flow` creates its own;
   - contract: from the project's OpenAPI, if there is one; otherwise from the client's request and response classes and from existing tests. What was deduced from the code goes to the report as "contract not confirmed with the partner". Never real data or credentials.
4. **Topics:** write in `topics.txt` every topic the app consumes or publishes to, dead letter ones included, with the real number of partitions. `up.sh` creates them before the app starts; automatic creation is off, so a forgotten one shows up as an error.
5. Variable name: uppercase, `.` becomes `_`, `-` disappears (`shipping.base-url` → `SHIPPING_BASEURL`). If the yaml already uses `${SHIPPING_URL}`, set `SHIPPING_URL`.
6. A required property without a value gets a **fake** local value. Never copy credentials from `.env`, the shell or another environment.
7. A private Maven repository needs the user's `settings.xml`: ask for permission and pass it as the `maven_settings` secret, without copying the file. Gradle with a private repository: build the jar on the host.
8. **Leave the scripts in the project**, so the team can repeat it without the skill:

```bash
cp <skill>/templates/local/{up.sh,test.sh,down.sh,README.md} resilience/
cp <skill>/templates/local/gitignore resilience/.gitignore
mkdir -p resilience/bin && cp <skill>/scripts/{chaos.py,flow_plan.py,res_yaml.py} resilience/bin/
chmod +x resilience/*.sh
```

   Adjust the seed's user/database in `up.sh` (or the client, if it is not Postgres) and fill in `README.md` with the real scenarios. Only leave in `scenarios/` scenarios already adjusted to the project: `test.sh` runs all of them. If `resilience/` already has these files, use them and update only what changed; do not overwrite the team's adjustments.

**Real or simulated?** The service under test always runs for real, endpoints and consumers included.

| Piece | In the tests |
|---|---|
| the service's endpoints and consumers | real; the test sends the request or publishes the message that starts them |
| partner APIs | WireMock stub |
| topics | real, in a local Kafka |
| whoever publishes to a topic the service consumes | simulated: `trigger` of the flow or `messages` of the scenario, in the event's real format |
| whoever consumes what the service publishes | not simulated: a step with a `kind: kafka` store reads the topic and counts the messages |
| database, Redis | real, in containers, behind Toxiproxy |

Avro/Protobuf with a Schema Registry, gRPC, RabbitMQ and SQS are not automatic: keep the step with `skip: <reason>`, or adapt it with a `command` fault and effect.

**Keep the isolation.** The app stays only on the `internal` network; do not put it on the `chaos` network nor publish a port directly on it to "make it work". A call that fails for lack of a route is a URL forgotten in step 3. Host fixed in the code: use a network alias on Toxiproxy or record it as not tested.

**Do not enable the `chaos` profile in the "before" run.** It sets timeouts, pool and graceful shutdown that the project may not have. A Chaos Monkey scenario requires the dependency in the project; in the audit, prefer external failures (Toxiproxy, WireMock, Docker).

## 4. Bring it up

```bash
./resilience/up.sh            # validates compose, builds, waits until healthy, applies seed.sql
./resilience/up.sh --fresh    # same, deleting this compose's data first
./resilience/up.sh --two      # also a second instance (chaos-app-2), for scheduled jobs and locks
```

It failed: read the log and fix the **environment configuration** (variable, Java version, module). If after 3 different fixes it does not come up, stop, show the error and deliver what is ready. Do not change business code for the app to come up.

**Schema and data:** Flyway/Liquibase run on startup. Without migrations, use the project's scripts; only as a last resort `SPRING_JPA_HIBERNATE_DDL_AUTO=update`, noting that the schema may differ (a missing unique constraint changes the result). Insert the minimum data (customer, SKU, stock) with SQL in `resilience/seed.sql`, repeatable (`on conflict do nothing`).

## 5. Smoke test before any failure

- [ ] One request to the scenario's endpoint returns success with coherent data.
- [ ] The call went through the right path: `curl localhost:8089/__admin/requests/count -d '{}'` increased, and the row appeared in the database.
- [ ] The invariants' tool works. `sql:` requires `psql` on the host; without it use `command: "docker exec chaos-postgres psql -U app -d app -tAc \"select …\""`. Kafka: `kcat` or `via: docker:chaos-kafka`.
- [ ] Authentication solved with a fake local token/user; do not turn security off in the code.

## 6. Run and interpret

`./resilience/test.sh <scenario>` runs one; without arguments it runs all scenarios and recreates the data between them; `--all` includes the flows and `--quiet` prints only what did not hold. `results/last.tsv` keeps the last run for `state.py`. The raw report goes to `resilience/results/`; the analyzed one, to `experiments/`. Calibrate `steady_state` with the **measured** baseline, not with the template's value; `assertions` comes from what the business needs and does not change after seeing the result.

| `chaos.py` exit | `test.sh` summary | Means in the audit |
|---|---|---|
| 0 | `HELD` | the app held, with the failure proven by `fault_check`: downgrade the finding. With "fault not proven, on purpose" in the report, check by hand that it hit the path |
| 1 | `REFUTED` | proven weakness: assertion or invariant violated |
| 1 | `SILENT SUCCESS` | only in flows: an effect is missing and nothing shows it. Worse than a visible error |
| 1 with "not verified" or "not injected" | `INCONCLUSIVE` | a problem in the test, not in the app: fix it and run again |
| 2 | `DID NOT RUN` | it did not run (no-go, invalid scenario) or did not undo the failure: does not count as a result |
| 1 with "did not recover" | `REFUTED` | the failure ended and the service did not come back in time: retries, circuit, pool or connections that do not recover |
| 2 with "fault not confirmed" | `INCONCLUSIVE` | the failure did not reach the app or the step: fix the route or the injection |

**Long flow:** `./resilience/test.sh --flow <name>` generates the scenarios of `flows/<name>.yaml` and runs the baseline first; if it fails, nothing else runs. Each scenario uses its own message, so the environment is recreated only when the previous one may have left the message in process. Add one proxy per store in `toxiproxy.json`, and one database per `DataSource` with a script in `/docker-entrypoint-initdb.d/`.

Between scenarios that write data, go back to the initial state (`up.sh --fresh`). Check that `python3 resilience/bin/chaos.py cleanup --list` and `toxic list` are clean.

The numbers are good for comparing before and after on the same machine; they do not predict production capacity.

**Cold JVM:** right after startup the baseline p99 is higher and may cause a no-go. Warm it up with a few dozen requests before calibrating `steady_state`, and leave slack in it, because `test.sh` recreates the app between scenarios.

## 7. Shut down

```bash
./resilience/down.sh
```

Deletes only this compose's containers and volumes (`resilience-chaos`). Tear it down when done, unless the user is going to fix things right away or asks to keep it; in that case, give them the command. Never use `docker system prune`.
