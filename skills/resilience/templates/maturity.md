# Resilience maturity — <service/team>

> Reference: `references/experiments.md` §4. Save alongside the gamedays (`resilience/gamedays/maturity.md`) and review every quarter.
> Assessment date: <YYYY-MM-DD> · Assessed by: <name> · **Current level: <L0 | L1 | L2 | L3 | L4>**
> The blast radius limits are a heuristic for starting small, not an industry standard: adjust them with the team.
> The rule that does not change: **move up a level only after passing at the level below**.

## Levels

| Level | Where the failure is injected | Suggested blast radius | In one sentence |
|---|---|---|---|
| **L0** | nowhere | — | "we think it holds up" |
| **L1** | integration tests (Testcontainers) | the test | failures reproduced in CI |
| **L2** | local compose / ephemeral environment | the whole local environment | versioned experiments with before/after |
| **L3** | shared staging | 1 instance or ≤ 5% of traffic, ≤ 10 min | experiments with notice, automatic abort and alerts |
| **L4** | production, recurring | ≤ 1% of traffic or 1 pod, ≤ 5 min, business hours | continuous chaos with kill switch and approval |

This skill executes L1 and L2. L3+ it plans, and executes only with explicit confirmation and `--allow-remote`.

## Criteria for moving up a level

### L0 → L1
- [ ] Explicit timeout on all I/O (HTTP, database, cache, broker) — `scan_risks.py` with no timeout findings
- [ ] At least one `FaultInjectionIT` (Testcontainers) reproducing the most likely failure, running in CI
- [ ] Endpoints with an effect and consumers have a duplication test (invariant checked in the database)

### L1 → L2
- [ ] `resilience/docker-compose.chaos.yaml` brings up the environment with the dependencies behind Toxiproxy
- [ ] Versioned scenarios in `resilience/scenarios/` for the audit's failures (at least the critical and high ones)
- [ ] Each experiment with a report (hypothesis, abort, before/after table, invariants) in `resilience/experiments/`
- [ ] Pattern metrics exposed (Resilience4j through Actuator/Micrometer)

### L2 → L3
- [ ] All L2 scenarios passing consistently (hypothesis confirmed) for <4> weeks
- [ ] Alerts and dashboards for the patterns (open CB, non-empty DLT, lag, pool) — `observability` skill
- [ ] Automatic abort tested (the experiment stops by itself when the limit is exceeded)
- [ ] Notice process: channel, window, on-call aware, abort owner
- [ ] At least one gameday run with a debrief and closed tickets
- [ ] Scenarios mapped to Chaos Mesh/Litmus (`references/injectors.md` §8), if staging is Kubernetes

### L3 → L4
- [ ] L3 stable for <8> weeks, with no incident caused by an experiment
- [ ] Kill switch that turns off any experiment in seconds, tested
- [ ] Formal approval (service owner + SRE/platform) and a written policy of hours and limits
- [ ] SLOs and error budget defined; an experiment only runs with budget available
- [ ] Runbooks for each failure in the catalog the service has already suffered

## Checklist for the current level (<Lx>)

Copy here the criteria of the current level and of the next one, and mark the real state.

| Criterion | State | Evidence (link, file, PR) | Missing |
|---|---|---|---|
| <Explicit timeout on all I/O> | <✅ / ⚠️ / ❌> | <`resilience/audit.md` §matrix> | <Redis without a timeout> |
| <FaultInjectionIT in CI> | | | |
| <…> | | | |

## Next step

- Target level: <Lx+1> by <date>
- Blockers: <…>
- Actions (with owner): <…>
