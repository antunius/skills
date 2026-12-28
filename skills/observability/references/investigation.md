# Investigation: first checks that run

Read in the `alerts` and `runbook` modes, when writing runbooks, and in `debug` and `incident`, when an alert fired. The first ten minutes of an incident are always the same queries. Written down as text, each person runs them by hand, at night, and skips some. Written as checks, they run in seconds and always the same way.

## 1. What goes in the file

`observability/runbooks/<runbook>.checks.yaml`, next to the `.md` (template: `runbook.checks.yaml`). **One per page.** The `.md` explains, the checks measure; the mitigation stays in the `.md`.

- **One check per known hypothesis**, taken from the "Common hypotheses → action" table and from the causes of past incidents. Three to seven: beyond that nobody reads the result.
- **Start with what changes most:** critical dependencies, the last deploy, saturation (pool, queue, memory), traffic outside the normal range.
- **A check points at a cause, not at the symptom.** Repeating the condition of the alert always matches and says nothing.
- **Only metrics that exist.** Check each name against `/metrics` or the backend. A hypothesis without a metric is a telemetry gap: say so and propose the instrumentation; do not write a query that will never return anything.
- `then` is an instruction for a person. Nothing here changes the system: an automatic action based on a wrong lead makes the incident worse.

## 2. Reading the result

| Result | Means | Do |
|---|---|---|
| `MATCH` | the condition is true at that moment | confirm in a trace or a log, then follow `then` |
| `no` | the condition is false | set the hypothesis aside |
| `no data` | the query returned nothing | **still open**: check it by hand |

- Several matches: a slow dependency also fills the pool. Look for the one that started **first**.
- None: the cause is new. Slice the errors by `http.route`, `error.type` and `service.version` (`debug` mode) and add a check with what you find.
- A telemetry outage makes everything `no data`. Check the watchdog before concluding anything.

## 3. Prove it before trusting it

Checks are code: they are versioned, reviewed and tested.

1. `python scripts/investigate.py --validate observability/runbooks`: format.
2. **Against a past incident:** `--at <a moment in the middle of it>`. It must find the known cause. Run it also at a healthy moment: whatever matches there is noise.
3. **In the drill** (`critical-journeys.md` §6): with the failure injected, run the checks as well as the alert.

Without a past incident or a drill, say that the checks were only validated in format.

## 4. Keep it alive

After each incident: did the checks find the cause? If not, a new check is one of the corrective actions (`incidents.md` §7). A check that never matched in several incidents goes away.
