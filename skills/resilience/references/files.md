# Files: where to save, templates and scripts

Paths start at the skill's folder. `resilience/` is the folder in the project.

## Where to save
Templates in `templates/` are models: copy them to the project and fill them in, never edit the template.

1. If the project already has an operations/chaos testing folder (`chaos/`, `resilience/`, `ops/`, `deploy/`), use it.
2. Otherwise, create `resilience/` at the root:
   ```
   resilience/
   ├── README.md   up.sh   test.sh   down.sh   .gitignore   # bring up, test, tear down
   ├── bin/chaos.py   bin/flow_plan.py   bin/res_yaml.py      # runner copied from the skill
   ├── audit.md
   ├── state.json                 # registry: what was analyzed, each test and its last result (versioned)
   ├── docker-compose.chaos.yaml   toxiproxy.json   topics.txt
   ├── wiremock/mappings/ok/       # healthy stubs, loaded on startup      wiremock/mappings/faults/   # only during a test
   ├── docker-compose.app.yaml     Dockerfile.chaos (+ .dockerignore)   seed.sql
   ├── scenarios/<fault>.yaml      # input of chaos.py, versioned
   ├── flows/<flow>.yaml           # long flow, step by step; generates scenarios/<flow>/
   ├── experiments/YYYY-MM-DD-<target>.md
   └── gamedays/YYYY-MM-DD.md
   ```
3. Fix code and integration tests go in the code's normal place (`src/main`, `src/test`), following the project's packages. The tests of proven failures go together in `src/test/java/<package>/resilience/`; tests that already exist elsewhere are not moved. `application-chaos.yaml` goes in `src/main/resources` or `src/test/resources`.

## Templates

| File in `templates/` | Becomes, in the project | When |
|---|---|---|
| `audit-report.md` | `resilience/audit.md` | `audit` |
| `docker-compose.chaos.yaml`, `toxiproxy.json`, `topics.txt`, `wiremock/mappings/*` | `resilience/` | `inject`, `verify` |
| `local/*` (`gitignore` becomes `.gitignore`) | `resilience/` | whenever you assemble the environment |
| `docker-compose.app.yaml` | `resilience/` | bring the app up in compose, isolated from the internet |
| `Dockerfile.chaos`, `Dockerfile.chaos.dockerignore` | `resilience/` | project without a Dockerfile that compiles on its own |
| `application-chaos.yaml` | `src/main/resources/application-chaos.yaml` | point the app to the proxy, Chaos Monkey |
| `scenarios/*.yaml` (and the `.sql` of the same name) | `resilience/scenarios/` | `inject`, `verify` |
| `flows/*.yaml` | `resilience/flows/` | flow with several steps: one failure per step |
| `experiment-report.md` | `resilience/experiments/YYYY-MM-DD-<target>.md` | every experiment |
| `resilience4j.application.yaml` | merge into `application.yaml` | `fix` with Resilience4j |
| `tests/*` (`KnownFailure`, `FlowStepFailureTest`, `FlowStepFailureIT`) | `src/test/java/<package>/resilience/` | every proven failure |
| `patterns/*` (idempotency, idempotent steps, inbox, outbox, saga, scheduled job) | `src/main/...` + SQL migration | `fix` for business rules/consistency |
| `FaultInjectionIT.java` | `src/test/java/...` | every `fix` |
| `skill-gap.md` | `resilience/experiments/YYYY-MM-DD-<name>.skill-gap.md` | a rule of the skill failed or does not exist for a failure that reached production |
| `gameday.md`, `maturity.md` | `resilience/gamedays/` | `gameday` |

## Scripts

3.9+, standard library only; they use PyYAML if installed. Common contract: `--format text|json|markdown`, `--output FILE`, exit **0** ok, **1** findings/hypothesis refuted, **2** invalid input or no-go.

- `python scripts/scan_risks.py <repo>` — heuristic scan of Java/Kotlin, `application*.{yml,yaml,properties}`, build files and migrations (`.sql`, `.js`): clients without a timeout, retry without idempotency, dual write, several remote effects without a saga, writes to several databases/stores in one flow, remote write in a transaction or loop, swallowed error, failure result nobody checks, error lost in the background, listener without dedupe/DLT, scheduled job that every instance repeats, commit before the effect, check-then-act, read-modify-write without `@Version`, POST without an idempotency key, liveness with a dependency, missing graceful shutdown, Redis/Hikari without a timeout, query filter or foreign key without an index (`RES-DB-03`, compared with the `.sql` migrations in the dialect of PostgreSQL, MySQL/MariaDB or Oracle; tables without readable DDL come out as a warning); in MongoDB, filter without an index, `@Indexed` that nothing creates and no operation timeout (`RES-MONGO-*`, indexes read from the code and the `.js` migrations); in Redis, `KEYS`/`FLUSHALL`, data and locks that never expire (`RES-REDIS-*`); in Elasticsearch, leading wildcard, exact filter or sort on a text field, forced refresh and `bulk` errors nobody reads (`RES-ES-*`). The rules of a store run only when the project uses it; `stores` (a line in text and markdown, a list in JSON) says which ones were recognized in the configuration, the build files and the code, and a store missing there was not checked. **Several services in one repository: run one scan per service**, on its folder, because everything in the folder is read as one service (more than one relational database gives a warning). What each store has: `references/modes/audit.md`, "What each data store has". `--fail-on high|medium|low`. `--flows` prints, instead of the findings, the inventory of listeners, write endpoints and jobs with two or more writes, step by step. `--failure-points` prints every external call, read or write, reached from each endpoint, listener, job or startup hook, with what was already done, who finds out if it fails and the timeout; calls with no entry point are listed apart. It does not follow reflection, aspects or code inside libraries. Every finding is a hypothesis: confirm it in the code.
- `python scripts/chaos.py scenario validate <scenario.yaml>` — checks hypothesis, abort, invariants and maturity without touching anything.
- `python scripts/chaos.py scenario run <scenario.yaml>` — baseline (steady state) → go/no-go → injects (Toxiproxy, WireMock, Docker, Chaos Monkey, Kafka through kcat/docker, command) → concurrent load with automatic abort → **undoes everything** (`finally`, also on Ctrl+C and SIGTERM) → measures the `recovery` → checks assertions and invariants. `--dry-run` shows the plan. Asynchronous flow (202 + worker): `hold_after_load_s` keeps the fault after the load, and `timeout_s` on a `command` invariant allows waiting more than 60 s. A target outside localhost requires `maturity: L3+` and `--allow-remote` — **only pass this flag with explicit confirmation from the user**.
- `python scripts/chaos.py flow validate|expand <flow.yaml>` — turns the description of a long flow into one scenario per step and failure, plus crash, duplicate, commit error and long outage (`--level full` for more). Refuses a step without a failure or a `skip: <reason>`. Verdicts include `SILENT SUCCESS`: an effect is missing and nothing shows it (`references/injectors.md` §9).
- `python scripts/state.py status|register|results|save|forget <repo>` — registry of the project's tests: what changed since the last run. Stays in the skill; is not copied. Use in `references/returning.md`.
- `python scripts/chaos.py cleanup` — undoes what a run killed with `kill -9` left on. Each undo is recorded in `~/.local/state/resilience-chaos/` before the failure goes in; with something pending, `scenario run` refuses to start. `--list` only shows it.
- `python scripts/chaos.py unmatched` — calls the app made that no WireMock stub answered.
- `python scripts/chaos.py toxic list|add|remove|reset` — manual control of Toxiproxy.
- Tests: `python3 -m unittest discover -s scripts/tests`.
