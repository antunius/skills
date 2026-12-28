# Fields of a flow (`resilience/flows/*.yaml`)

Everything `flow validate` and `flow expand` accept. There is no need to read `flow_plan.py`: `python3 resilience/bin/chaos.py flow validate <file>` names what is wrong, and `flow expand <file> --out <folder>` writes the scenarios to look at. A commented example is in `templates/flows/kafka-consumer-many-steps.yaml`. Scenario fields are in `references/scenario-format.md`.

## Top level

| Field | Content |
|---|---|
| `name` | required; lowercase, digits and `-`; prefix of the generated scenarios |
| `target` | base URL of the app (default `http://localhost:8080`) |
| `key` | `text` (default), `uuid` or `number`: each scenario uses its own `{key}` |
| `trigger` | how the flow starts, below; it has to contain `{key}` |
| `stores` | where the steps write, below |
| `steps` | at least 2, in the order of `scan_risks.py <repo> --flows` |
| `failure_visible` | required with a `kafka` trigger: where a failure shows up. Items: `{dlt: topic}`, `{lag: group}` (both need a `kafka` trigger), `{sql, store}` (postgres store) or `{command}`; optional `name` |
| `success` | how the flow says it finished: `{sql, store}` or `{command}` |
| `crash` | `container`, `after` (name of a step other than the last; default the middle one), `delay_s`, `startup_s`; `crash: null` if it cannot be killed. The step after `after` needs a `table` or a store with `proxy` |
| `timing` | seconds: `hold_s` 10, `settle_s` 45, `outage_s` 60, `hang_s` 15; `max_poll_interval_s` (with `--level full`) |
| `toxiproxy` | Toxiproxy URL, if not the default |

## `trigger`

| `type` | Fields |
|---|---|
| `http` | `path`; `method` (POST), `body`, `headers`, `client_timeout_s` (30) |
| `kafka` | `topic`, `value`; `message_key` (`{key}`), `via` (`docker:chaos-kafka`), `broker` (`localhost:9092`), `producer_cmd`, `tools_dir` |

## `stores`

A map `name: {kind, …}`.

| `kind` | Required | Optional |
|---|---|---|
| `postgres` | `container`, `user`, `database` | `proxy` (for steps without `table`) |
| `http` | `proxy`, `wiremock`, `path` (regular expression) | `method` (POST), `contains` (`{key}`), `idempotency_header`, `error_body` |
| `kafka` | `container` (topics the flow publishes to) | `broker`, `tools_dir` |
| `proxy` | `proxy` (Redis, Mongo, S3, SMTP…) | |

## `steps`

| Field | Content |
|---|---|
| `name`, `store` | required; names are unique |
| `effect` | how many times the step was applied for `{key}`: SQL (postgres), a shell command printing a number (proxy), or a map with `command`, `http`… and `expect`. `http` and `kafka` stores need none |
| `table` | postgres: fails only this step, through a trigger |
| `trigger_when` | SQL condition that tells apart two steps on the same table |
| `topic` | required on a `kafka` store |
| `critical` | also runs the `full` failures of the step |
| `accessory` | may be missing, must not stop the others |
| `faults` | replaces the default list, names below |
| `skip` | reason for not testing it; the step stays in the report |

A postgres step needs `table`, or a `proxy` on its store, or `skip`.

## Failures by kind

| Store | Default | With `--level full` or `critical: true` |
|---|---|---|
| postgres with `table` | `error`, `timeout` | `deadlock`, `duplicate-key`, `connection-killed` |
| http | `unavailable`, `response-lost`, `error-in-body` | `rejected`, `rate-limited`, `empty-body` |
| kafka | `refused` | |
| proxy, postgres without `table` | `unavailable`, `timeout` | |

Added without being written: baseline, duplicate (message or request), crash in the middle, commit error (first postgres step with `table`) and long outage of the last essential step. `--level full` also adds, for a `kafka` trigger, poisoned message, new field and slow flow.
