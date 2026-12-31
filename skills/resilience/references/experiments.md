# Failure experiments

An experiment is a question with a measurable answer: "when X fails, does the system do Y?". Without a hypothesis, injecting failures is just breaking things.

## 1. The 9-step loop

| # | Step | What to write | Example |
|---|---|---|---|
| 1 | **Steady state** | metric that represents "working" and its normal range, measured beforehand | `POST /checkout`: error < 1%, p99 < 800 ms; 1 charge per order |
| 2 | **Hypothesis** | the expected behavior **under failure**, falsifiable | "With shipping at 3 s, `/checkout` responds in < 1.5 s with estimated shipping and error < 1%" |
| 3 | **Variable** | one failure from the catalog, with parameters | toxic `latency` 3000 ms ± 200 on the `shipping` proxy |
| 4 | **Blast radius** | what may be affected and how far | local compose only; 200 requests, 20 concurrent |
| 5 | **Abort** | numeric limits that stop the experiment and who decides | error > 50% or p99 > 10 s → removes the failure |
| 6 | **Run** | `chaos.py scenario run` | — |
| 7 | **Analyze** | hypothesis confirmed or refuted, with numbers | p99 = 9.8 s, 34% errors: refuted |
| 8 | **Act** | pattern applied or ticket with an owner | 800 ms timeout + CB + estimated fallback |
| 9 | **Document** | report + versioned scenario + test in CI | `resilience/experiments/…md` |

Hypothesis rules:
- **One variable at a time.** Two failures together only after each one has passed on its own.
- **Falsifiable**: it has a number. "The system holds up" is not a hypothesis; "error < 1% and p99 < 1.5 s" is.
- **Includes a business invariant** whenever the operation has an effect (charge, stock, balance, order, event).
- Written **before** running. A hypothesis adjusted after the result is rationalization.

## 2. Business invariants

What must remain true after the failure, regardless of HTTP status:

| Domain | Invariant | How to check (`invariants:` section of the scenario) |
|---|---|---|
| Payment | at most 1 charge per order/idempotency key | `select count(*) from charge where order_id = :id` = 1 |
| Stock | never negative; reserved + available = total | `select min(quantity) from stock` ≥ 0 |
| Balance/ledger | balance = sum of the entries | `select abs(a.balance - sum(e.amount))…` = 0 |
| Messaging | each `eventId` applied once | `select count(*) - count(distinct event_id) from processed` = 0 |
| Order | no `CONFIRMED` without an `APPROVED` payment | join + count = 0 |
| Saga | no saga stuck in an intermediate state beyond the timeout | count by state + age |
| Outbox | every order has an event; no event without an order | orphan count = 0 |

If the invariant cannot be queried (third-party database), use the API (`http:` + `json_path`) or a command (`command:`) that prints a number.

## 3. Go/no-go

Before **any** injection, all of these true:

- [ ] Steady state measured now and within range (`chaos.py` measures a baseline first and refuses to continue if it is already bad — failure on top of failure teaches nothing).
- [ ] Hypothesis written, with a number.
- [ ] Numeric abort criterion and someone (or the script) to execute it.
- [ ] Environment compatible with the maturity level (table below).
- [ ] Rollback of the failure known and tested (the script undoes it in `finally`; for L3+, rehearsed in staging).
- [ ] For L3+: on-call and affected teams notified, window agreed, explicit confirmation from the user.

## 4. Maturity and blast radius

| Level | Where it runs | Suggested limit | Prerequisite |
|---|---|---|---|
| **L0** | nothing yet | — | — |
| **L1** | Testcontainers / integration test | the test | timeouts and integration tests in place |
| **L2** | local compose or ephemeral environment | the whole local environment | versioned scenarios, before/after report |
| **L3** | shared staging | 1 instance or ≤ 5% of traffic, ≤ 10 min | metrics and alerts for the pattern (`observability`), automatic abort, notice to the team |
| **L4** | production, recurring | ≤ 1% of traffic or 1 pod, ≤ 5 min, business hours | L3 stable for weeks, kill switch, formal approval |

The limits are an **internal heuristic** for starting small, not an industry standard: adjust them with the team. The rule that does not change: **grow only after passing at the lower level**. This skill executes L1 and L2; L3+ it plans, and executes only with explicit confirmation and `--allow-remote`.

## 5. Measurement

- Load: `chaos.py` fires N requests with C in parallel (urllib, no dependencies) and measures status, latency, p50/p95/p99, error rate, client timeouts. For realistic load (ramps, thousands of rps) use k6/Gatling and use `chaos.py` only to inject (`--no-load`).
- On the service side, watch at the same time: active Tomcat threads (`tomcat_threads_busy_threads`), Hikari connections (`hikaricp_connections_active`/`pending`), CB state (`resilience4j_circuitbreaker_state`), consumer lag. If the service does not expose these, the gap becomes an item for the `observability` skill.
- Compare **same scenario, same load, same machine** before and after.

## 6. Anti-patterns

| Anti-pattern | Why it is bad | Do |
|---|---|---|
| Breaking without a hypothesis | there is no way to say whether it passed; it becomes a demo | write the hypothesis with a number first |
| Starting at full scale | the experiment becomes the incident | L1 → L2 → L3, one variable at a time |
| Finding without follow-up | the same incident comes back | fix now or a ticket with an owner and date |
| Loosening the assertion when it fails | hides the weakness | go back to `fix` |
| Checking only the HTTP status | 200 with a duplicate charge is false success | business invariant |
| Forgetting the failure turned on | the next test lies | the script undoes it in `finally`; `chaos.py cleanup` after a killed run |
| Passing without proof that the failure hit | the app may not even go through the proxy | `fault_check` |
| Stopping when the failure ends | a circuit that never closes or a retry storm shows up only afterwards | `recovery` |
| Running in shared staging without notice | breaks another team's work | L3 requires notice and a window |

## 7. Done when

- Result recorded against the hypothesis (confirmed/refuted, with numbers).
- Each weakness has a fix applied and verified, or a ticket with an owner.
- The scenario became a recurring test (IT with Testcontainers in CI, or a scenario in `resilience/scenarios/` run periodically) — or was retired with a written reason.
