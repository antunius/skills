# Fields of a scenario (`resilience/scenarios/*.yaml`)

Everything the runner accepts. There is no need to read `chaos.py`: `chaos.py scenario validate <file>` names what is wrong and `scenario run --dry-run` shows what would be done. Long flows have their own format, explained in `templates/flows/kafka-consumer-many-steps.yaml`.

| Field | Content |
|---|---|
| `name`, `description` | the same name as the file |
| `maturity` | `L1`, `L2` (local only), `L3`, `L4` (require `blast_radius`) |
| `target` | base URL of the app |
| `instances` | `1` (default) or `2`: also needs `chaos-app-2` healthy (`up.sh --two`; `test.sh` starts it by itself) |
| `hypothesis` | what must happen, with a number |
| `abort` | `max_error_rate` and/or `max_p99_ms`; `min_requests` (default 20) before it counts |
| `steady_state` | `max_error_rate`, `max_p99_ms`: measured without the failure; outside it, nothing is injected. `expect_status` when the healthy answer is not the one in `assertions` (200 here, 503 there) |
| `faults` | list, below |
| `load` | `method`, `path`, `headers`, `body`, `requests`, `concurrency`, `client_timeout_s`, `retries`, `idempotency_key`: `none`, `same` (every request with one key) or `unique` |
| `hold_s` / `hold_after_load_s` | seconds with the failure on: without `load` / after the `load` |
| `assertions` | `max_error_rate`, `max_p99_ms`, `expect_status: [200, 409]`. An error is a timeout, no connection, or a status outside `expect_status`; without that list, 5xx |
| `fault_check` | list in the format of `invariants`, read **while the failure is on**: proof that it reached the app. If it does not hold, the result is `INCONCLUSIVE`. Required with `toxic`, `proxy-down` and `chaos-monkey` |
| `no_fault_check` | the reason why there is no proof; goes to the report. Only when there really is no symptom to read |
| `recovery` | below: how long the service takes to be well again after the failure ends |
| `command_hosts_ok` | hosts that appear in a command only as text (the body of a request); see "Local only" |
| `invariants` | list, below, checked **after** the failure is undone. Required with a POST, PUT or PATCH load |

## `faults`

Optional in all: `when: before` (default) or `during`, with `delay_s`. Undone at the end, except a published message, `docker` `restart`/`signal`, `limit` without `restore_memory`/`restore_cpus`, and a `command` without `undo`.

| `type` | Fields |
|---|---|
| `toxic` | `proxy`, `toxic` (`latency`, `timeout`, `reset_peer`, `bandwidth`, `slicer`, `limit_data`, `slow_close`), `attributes`, `stream`: `downstream` = the response (the partner applied it), `upstream` = the request; `toxicity` 0 to 1 |
| `proxy-down` | `proxy` |
| `wiremock` | `url`, and `mapping` (inline stub) or `mapping_file` (relative to the scenario). Use `priority: 1` to beat the healthy stub |
| `docker` | `container`, `action` (`stop`, `kill`, `pause`, `restart`, `signal`, `limit` with `memory`/`cpus`) |
| `kafka-publish` | `topic`, `messages: [{key, value}]`, `repeat`, `order: reverse`, `via: kcat` or `docker:chaos-kafka` with `producer_cmd: /opt/kafka/bin/kafka-console-producer.sh`, `broker` |
| `chaos-monkey` | `actuator`, `assaults`, `watchers` |
| `command` | `run`, `undo`: any shell command. Also prepares data; if it exits with an error, the scenario does not run |

## `fault_check`

A proxy the app does not go through accepts the failure, nothing happens and everything passes. The check reads a symptom **in the app**, never the injector:

It is also read right before the failure: if it already holds, it was left by an earlier run and the result is `INCONCLUSIVE`. `since_fault: true` counts only what a counter grew (`measurements.0.value`) or, with `wiremock`, the calls that were not in the journal yet. `timer: <url>` reads a timer of the Actuator and gives the average duration, in seconds, of the calls made since the failure went in (0 if there were none); prefer it to `MAX`, which a cold start or an earlier run also raises. `holds_before: true` skips the reading before the failure: for a check that is true before by nature, such as "nothing was applied", that waits for something, or that can only be read with the failure on. If the reading before fails for another reason than a metric that does not exist yet (404), the failure is not proven.

| Failure | Symptom |
|---|---|
| slow HTTP partner | `timer` of `http.client.requests`, filtered by `tag=uri:` |
| HTTP partner down | `http.client.requests` with `tag=outcome:UNKNOWN` (no answer: refused or timed out), `since_fault: true` |
| database or Redis down | aggregate `/actuator/health` answers 503 (confirm that it answers 200 without the failure) |
| slow database | `timer` of `hikaricp.connections.usage` |
| `wiremock` | automatic: the runner counts in the journal the calls that the failure's stubs answered, also when there is a `fault_check` for another failure. A stub that may not be called: `no_fault_check: <reason>` in that fault |
| `docker`, `kafka-publish`, `command` | the action itself failed or not; add a check if it has to fall at a precise point |

## `recovery`

```yaml
recovery:
  within_s: 60
  load: {method: GET, path: /orders/p-1}   # default: the scenario's load, with 20 requests, 5 at a time
  checks:                                  # same format as `invariants`
    - {name: circuit closed, http: "GET http://localhost:8080/actuator/metrics/resilience4j.circuitbreaker.state?tag=name:shipping&tag=state:closed", json_path: measurements.0.value, expect: 1}
```

As soon as the failure is undone, repeats the load and the checks until everything is right in the same round; the report says after how many seconds. Out of time: `REFUTED`. The limits (`max_error_rate`, `max_p99_ms`, `expect_status`) come from `steady_state` unless given here. It runs **before** the invariants, and what it creates is counted by them: with a POST, PUT or PATCH load, `recovery.load` is required, so that this is a choice. A fallback answers 200 with the circuit open: only a check sees that it never closes. The checks over http are also called before the failure: one with nobody at its address even then (connection refused, unknown host) has a wrong address, and the result is `INCONCLUSIVE`, not `REFUTED`.

## Local only

In `L1` and `L2` nothing runs if an address is outside this machine: URLs, the `dsn` of `sql`, the `broker` of `kcat` and the hosts named in commands. For commands it is a **heuristic**: it reads URLs, the host options of `psql`, `mysql`, `redis-cli`, `kcat` and the Kafka tools, `host=` and `PGHOST=`, and the address given to `curl`, `wget`, `nc`, `telnet` and `ssh`. It does not see a host inside a script, a configuration file or a variable (of `${DB:-localhost}` it reads the default), nor a remote `DOCKER_HOST`. Read the commands in `scenario run --dry-run` before the first run.

## `invariants`

`name`, one source and `expect`, `expect_min` or `expect_max`. The source has to give **one number**:

| Source | Gives |
|---|---|
| `command` | the last line printed; `timeout_s` if it takes more than 60 s. Postgres without a client on the host: `docker exec chaos-postgres psql -U app -d app -tAc "select …"` |
| `sql` + `dsn` | the same, with `psql` on the host |
| `http` + `json_path` | a field of a JSON response |
| `wiremock: {url, method, path, contains}` | how many times the partner **applied** the call: 2xx answers only, and calls with the same `Idempotency-Key` count once. `path` is a regular expression; `stub: <name>` counts what that failure stub answered |

`test.sh` recreates the data before each scenario, except the first when it runs only plain scenarios: use values of its own (an id per scenario) so that one does not count the other's effects.
