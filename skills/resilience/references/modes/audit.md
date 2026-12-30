# Mode `audit`

Paths start at the skill's folder. `resilience/` is the folder in the project. The project already has `resilience/`? Start with `references/returning.md`.

- **Typical requests:** "is our service resilient?", "what happens if X goes down?", "review this project's resilience".
- **Steps:** one scan per service, on its folder: `python scripts/scan_risks.py <repo> --format markdown` `--flows` (the long flows, step by step) and `--failure-points` (**every external call, read or write**: what was already done and who finds out if it fails) → read each finding and each failure point in the code (the heuristic makes mistakes) → severity of each failure point by the rule below → failure point × protection matrix (`templates/audit-report.md`) covering HTTP, data stores (timeouts, pool, missing indexes and the rules of each one, see the last section), messaging, consistency, business rules, cache, lifecycle, overload, network/config → prioritize by business impact × probability.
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
  1. **Confirm once.** If the request already includes testing ("assess and test", "run a chaos test"), go ahead. Otherwise show the critical and high risks grouped by scenario (one `db-down` may prove several), the flows with their number of steps, and an estimated duration; let the user cut the list, and ask whether you may bring the app up in local Docker and run the experiments, saying what will be created in `resilience/` and that each proven failure becomes a test in `src/test/java/<package>/resilience/`. If they decline or no answer is possible (non-interactive run), deliver the report with the scenarios filled in, and still do steps 6 and 7.
  2. **Bring the environment up** with `references/environment.md`. A project without a Dockerfile is no obstacle: generate `resilience/Dockerfile.chaos` and the `docker-compose.app.yaml` overlay. The app's code does not change and the app has no way out to the internet.
  3. **Leave scripts ready and run through them.** Copy `templates/local/` and the runner to `resilience/`, with one healthy stub per partner operation and every topic (`references/environment.md` §3), and run with `resilience/test.sh --all --quiet`: this way the next run does not depend on this skill. A risk that cannot be proven like this, and every medium or low one left out, is marked as not tested, with the reason.
  4. **Make every step of each long flow fail, not a sample.** Confirm the `--flows` inventory in the code, write `resilience/flows/<flow>.yaml` (`references/flow-format.md`) with all the steps in order and run `resilience/test.sh --flow <flow>`. A step that cannot be tested keeps its line with `skip: <reason>` and goes to the report as an open item: it never disappears. Several flows: start with the one that moves money or stock and say which ones are left.
  5. **Update `audit.md`** with the result: proven, held or not tested. Reprioritize by the numbers; `SILENT SUCCESS` goes above a visible error.
  6. **Write a test for each proven failure.** Folder: `src/test/java/<package>/resilience/`, with `package <package>.resilience;`, helpers included; never the package of the production class, except for a test that needs something package-private. Marked `@KnownFailure` (`templates/tests/`, levels in `references/java-spring.md` §10). The test describes the right behavior, so it documents the failure without breaking the build, and it asks to have the mark removed once the failure is fixed. What only Docker proves (the process dying midway) stays as a scenario, with the reason. If the person declined changes outside `resilience/`, offer them instead.
  7. **Register everything, always,** also when nothing could run, compile or be brought up: `save` records what was analyzed, not a result. Use `scripts/state.py` (`references/returning.md`, "Saving"): each scenario, flow and Java test linked to its entry points, and a reason for each entry point left out. This is what makes the next run cheap.
  8. **Tear the environment down** and offer the `fix` for the proven ones. `audit` does not fix code without being asked.
- **Deliverable:** `resilience/audit.md`; if it ran, also scenarios and reports as in `inject`.
- **Multi-step flows** ("what if step 7 of 10 fails?"): for each long flow, fill in the template's per-step table (failure injected and result included) and go through "Several databases in the same consumer" and "Other long-flow scenarios" in `references/faults/consistency.md`. `--flows` lists the steps in order, with the store and the transaction of each one, including Spring events and lists of handlers. It does not follow reflective calls nor warns that `@Async` work outlives the message's commit: read the code.
- **Checklist:** [ ] every external call of `--failure-points` in the report, with what happens if it fails and its severity · [ ] every multi-step flow with an owner for each failure · [ ] each finding confirmed in the code · [ ] business invariants listed · [ ] every critical and high risk with an experiment scenario · [ ] each of them executed, or with the reason why not · [ ] steps tested/total stated for each long flow, with the reason for each step left out · [ ] each proven failure with a test, or with the reason why there is none · [ ] `up.sh`, `test.sh`, `down.sh` and `README.md` in the project, tested · [ ] contracts deduced from the code listed as "not confirmed with the partner" · [ ] `state.py save` accepted · [ ] the `stores` line of the scan checked against the real dependencies · [ ] missing indexes reported, and every warning of the scan (table or collection whose indexes it could not read, hidden timeout) checked or listed as not verified, never as a defect · [ ] environment torn down.

## What each data store has

Silence about a store is not a good result: say in the report what was checked.

| Store | Detect (`scan_risks.py`) | Prove | Fix |
|---|---|---|---|
| PostgreSQL | timeouts, pool, indexes (`RES-DB-*`) | one step at a time (trigger on the table) or the whole database | templates in `templates/patterns/` |
| MySQL/MariaDB | the same, with its own syntax, locks and foreign keys | only the whole database, through the proxy | advice in `faults/database.md`; the SQL of the templates is for Postgres: adapt and test it |
| Oracle | the same, with its own syntax, locks and foreign keys | only the whole database, through the proxy | as in MySQL |
| MongoDB | indexes, `@Indexed` that creates nothing, timeout (`RES-MONGO-*`) | only the whole store, through the proxy | advice in `faults/mongodb.md`, no template |
| Redis | timeout (`RES-CACHE-01`), blocking commands, expiration of data and locks (`RES-REDIS-*`) | only the whole store, through the proxy | advice in `faults/cache.md`, no template |
| Elasticsearch | wildcard, exact filter on text, refresh, bulk errors (`RES-ES-*`) | only the whole store, through the proxy | advice in `faults/elasticsearch.md`, no template |
| SQL Server, Cassandra, DynamoDB | no rules of their own, not in `stores`: seen as places where a flow writes (SQL Server also gets the rules common to every SQL database) | only the whole store, through the proxy, if it runs locally | none |

- **Through the proxy:** `toxiproxy.json` brings Postgres and Redis; add an entry for another store, and point the app to it (`references/environment.md` §3).
- **Indexes created by hand** or by another team are invisible: the scan never connects to a database. Ask, or list them as not verified.
- A project that has only the **OpenSearch** client is not recognized: read the searches and the `bulk` calls by hand with `faults/elasticsearch.md`.
- What each group of rules does not read is in its page in `references/faults/`.
