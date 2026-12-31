# Resilience tests — <service>

Brings the service up on your machine with local dependencies, causes real failures and shows whether it holds.

## Requirements

- Docker running
- Python 3.9+
- <`psql` / `kcat`: only if a scenario uses it; delete the line if not>

## Usage

From the project root:

```bash
./resilience/up.sh                    # brings everything up (slow the first time: pulls images and compiles)
./resilience/test.sh                  # runs every scenario
./resilience/test.sh --all              # scenarios and long flows; add --quiet to see only what did not hold
./resilience/test.sh http-latency     # runs only one
./resilience/test.sh --flow <name>    # long flow: makes each step of flows/<name>.yaml fail, one at a time
./resilience/up.sh --two              # also a second instance of the app (test.sh does it when a scenario needs it)
./resilience/down.sh                  # tears down and deletes the local data
```

Changed the code? Run `up.sh` again: it rebuilds. Then repeat the same scenario to compare.

## Scenarios

| Name | What it causes | Result on <YYYY-MM-DD> |
|---|---|---|
| `<http-latency>` | <shipping answers in 3 s> | <refuted: p99 9.8 s> |

## Reading the result

| Summary | Means |
|---|---|
| `HELD` | the service behaved as the hypothesis predicted |
| `REFUTED` | proven weakness; the numbers are in the report |
| `SILENT SUCCESS` | a step was lost and nothing shows it (no error, no DLT, or the flow says it finished) |
| `INCONCLUSIVE` | the failure did not go in, did not reach the service, or a check did not run: fix the test |
| `DID NOT RUN` | the service was already bad before the failure, invalid scenario or failure not undone: see the report |

Each run's reports are in `resilience/results/` (outside git). The full assessment is in `audit.md`.

## If something goes wrong

- **Port in use:** `docker ps` shows who uses it. Stop the other service or change the port in the compose files.
- **The app does not come up:** `up.sh` shows the log. A new variable in the project has to go into `docker-compose.app.yaml`.
- **An external call fails:** on purpose, the app has no internet access. Create a stub in `wiremock/mappings/ok/`; `test.sh` lists the calls left without one.
- **"Topic not created" or an unknown topic in the log:** add it to `topics.txt`.
- **A run was killed, or you suspect a failure was left on:** `python3 resilience/bin/chaos.py cleanup` undoes what a run recorded and did not undo (`test.sh` does it by itself). For toxics created by hand: `python3 resilience/bin/chaos.py toxic reset`.

## Files

`docker-compose.*.yaml` environment · `toxiproxy.json` proxies · `topics.txt` topics created before the app · `wiremock/mappings/ok/` simulated APIs, `faults/` their failures · `scenarios/` tests · `flows/` long flows, step by step (their scenarios are generated) · `seed.sql` initial data · `bin/` runner · `state.json` registry used by the `resilience` skill to know what changed: keep it in git, do not edit it by hand
