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
| `steady_state` | `max_error_rate`, `max_p99_ms`: measured without the failure; outside it, nothing is injected |
| `faults` | list, below |
| `load` | `method`, `path`, `headers`, `body`, `requests`, `concurrency`, `client_timeout_s`, `retries`, `idempotency_key`: `none`, `same` (every request with one key) or `unique` |
| `hold_s` / `hold_after_load_s` | seconds with the failure on: without `load` / after the `load` |
| `assertions` | `max_error_rate`, `max_p99_ms`, `expect_status: [200, 409]`. An error is a timeout, no connection, or a status outside `expect_status`; without that list, 5xx |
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

## `invariants`

`name`, one source and `expect`, `expect_min` or `expect_max`. The source has to give **one number**:

| Source | Gives |
|---|---|
| `command` | the last line printed; `timeout_s` if it takes more than 60 s. Postgres without a client on the host: `docker exec chaos-postgres psql -U app -d app -tAc "select …"` |
| `sql` + `dsn` | the same, with `psql` on the host |
| `http` + `json_path` | a field of a JSON response |
| `wiremock: {url, method, path, contains}` | how many times the partner **applied** the call: 2xx answers only, and calls with the same `Idempotency-Key` count once. `path` is a regular expression; `stub: <name>` counts what that failure stub answered |

`test.sh` recreates the data before each scenario, except the first when it runs only plain scenarios: use values of its own (an id per scenario) so that one does not count the other's effects.
