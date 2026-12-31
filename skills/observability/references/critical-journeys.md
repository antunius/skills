# Critical journeys

Read in the `plan`, `slo`, `alerts` and `audit` modes. Goal: no journey that costs money or customers stops without someone being told first.

## Contents
1. The user selects which ones
2. What every critical journey must have
3. The extreme failures (and the silent business ones)
4. Zero: when it is a failure and when it is normal
5. Severity and noise
6. Prove it with a real failure
7. Anti-patterns

## 1. The user selects which ones

The code shows the entry points; only the user knows which one hurts. **Never choose in silence.**

1. If `observability/critical-journeys.yaml` exists with `confirmed: true`, use it and do not ask again. Ask only about new entry points that look critical.
2. Otherwise, take the candidates from `coverage.md` (routes, consumers, jobs) and show them **to select, several at once** (`intake.md` §3), each with what happens if it stops:

   > **Which journeys are critical?** If one stops for 10 minutes, the company loses money or a customer complains.
   > a) Place an order (recommended) — `POST /orders`: without it there is no sale
   > b) Order confirmation (recommended) — consumer of `orders.created`: the customer waits for the e-mail
   > c) Product list — `GET /products`: annoying, but it does not stop the sale
   >
   > Left out: `POST /admin/reindex`, internal use.

   Then **wait**. Include journeys that do not start in this service (a job from another team, a partner's webhook) if the user mentions them.
3. In the same card, for `alerts` and only if the metrics backend cannot answer it: **when is it normal to have no traffic?** (never, at night, on weekends) It defines `traffic` (section 4).
4. Write the answer to `observability/critical-journeys.yaml` (template of the same name), with `confirmed: true`.

**The user said to decide alone, or nobody can answer (CI):** choose, record `confirmed: false`, and list the choice first among the pending decisions. **In `audit`** do not stop: assess the proposed list, record `SLO-08` and ask at the end.

## 2. What every critical journey must have

| Requirement | Without it |
|---|---|
| a **metric** of its own operation, emitted by the service | `MET-12` — instrument first; the other modes wait |
| an **outcome metric**, when "answered" is not the same as "done" (order created, payment captured) | the `no_outcome` case is blind |
| an **SLO** (`slo.md`) with burn rate alerts | `SLO-06`, `ALR-11` |
| an alert for **zero** | `ALR-12` |
| an alert for each other extreme failure and silent business failure (§3), or the reason why it does not apply | `ALR-13` |
| a "fires" and a "does not fire" test for each of those alerts | `ALR-14` |

Counters that only appear after the first event hide the first failure: start them at zero when the process starts (Micrometer: register the counter in the constructor; OTel: `add(0)` with the known attributes).

`python scripts/lint_rules.py observability/ --summary` checks everything and prints the table journey × failure case.

## 3. The extreme failures

The burn rate is good at "worse than usual" and silent at the extremes: without requests there is no error rate, and with few requests the minimum volume holds the alert back. Each case below needs its own alert, with the labels `journey` and `failure_case`:

| `failure_case` | What happens | Condition | Why the burn rate misses it |
|---|---|---|---|
| `stopped` | nobody gets there: DNS, gateway, broken button, client release, consumer disconnected, process stuck | volume = 0 **and** some was expected | no requests, no rate |
| `all_failing` | 100% errors | ≥ 5 attempts and no success in 15 min | below the minimum volume at night |
| `no_outcome` | it answers and does nothing: every card declined, validation refusing everyone, write skipped | successful answers and zero outcomes | 2xx and 4xx are "good" |
| `slow` | almost everyone waits longer than the client's timeout | > 50% above the timeout | low volume; the client has already given up |
| `dependency` | a critical dependency fails on every call, or the circuit breaker is open | ≥ 5 calls and no success; breaker open | shows the symptom, not the cause |
| `backlog` | messages wait and nobody processes them | age of the oldest message | what is not processed does not count as an error |
| `telemetry` | the service stopped reporting | `absent_over_time(...)` | the series disappear |

Rules and tests ready to adapt: `templates/critical-journeys.rules.yaml` and `templates/critical-journeys.test.yaml`. Scheduled jobs: "stopped" is `now − last success` (`alerting.md` §5).

### Silent business failures

The requests succeed, or nothing is waiting in a queue, and the business is still wrong. Same labels, same rule tests; the lint reports a missing one as a warning (`ALR-13`), so it does not break an existing build.

| `failure_case` | What happens | Metric | Condition | Does not apply when |
|---|---|---|---|---|
| `stuck` | records stay in an intermediate state: order `PENDING`, payment never settled | gauge: age of the **oldest** record in that state (`orders.pending.oldest.age`, unit `s`) | age > the deadline the business gives | the flow has no intermediate state |
| `divergence` | two sources disagree: paid and not confirmed, shipped and not invoiced | gauge: mismatches found by a reconciliation job, and the time of its last success | mismatches > 0, or the job stopped | a single local transaction writes everything |
| `degraded` | part of the attempts stop reaching the result: approval falls from 95% to 60% | the outcome metric over the attempts | ratio below a floor, or well below the same time in previous weeks, with a minimum volume | there is no outcome metric distinct from success |

- **`stuck` and `divergence` need no history:** the deadline and the grace period are business rules. Ask the user for them; never invent one.
- **The gauges read the database:** use an indexed query, export `0` when nothing is wrong, and aggregate with `max` (every replica reports the same value). A gauge that disappears is silent: assert it in a component test.
- **Divergence:** count only records older than the normal processing time (the grace period), or work in flight fires it.
- **`degraded` without history:** a comparison with `offset 1w` returns nothing and stays silent, so keep the fixed floor from the first day, marked as provisional. With some days of history, compare with the same time yesterday; with two weeks, with the previous two weeks. Require a minimum volume (50 attempts in the template): 1 refusal in 2 attempts says nothing.
- `no_outcome` is the total version of `degraded` (zero results). Both are needed.

**A stuck request is not in the duration metric:** it is recorded when the request ends. If everything hangs, the volume drops to zero and `stopped` fires. The runbook has to say so: look at active requests, threads and pools, not only at the gateway.

## 4. Zero: when it is a failure and when it is normal

`== 0` alone has two flaws: it wakes people up in the quiet hours, and it **does not fire when the series disappears** (`sum()` of nothing returns nothing, and nothing is not zero). Always `(sum(increase(...)) or vector(0)) == 0`, plus one of these conditions:

| `traffic` | Compare zero with | Note |
|---|---|---|
| `steady`, `seasonal` | the volume at the same time 1 and 2 weeks ago (the larger one) | two weeks, so that last week's incident does not hide today's; quiet hours stay quiet by themselves |
| consumer | messages waiting in the queue | an empty queue is a legitimate zero |
| `low`, or less than 1 week of history | a **synthetic probe** that makes the traffic | exclude it from the SLI (`alerting.md` §12); alert also when the probe itself disappears |

- **Volume and window:** with 20 expected events in the window, a zero by chance is practically impossible (e⁻²⁰). With 5, it happens in about 1 of every 150 windows. Widen the window until about 20 are expected; if that takes more than an hour, use the probe.
- **Holidays** fire a false alarm once: use a scheduled silence, do not loosen the rule.
- **Other backends:** the same idea with "no data"/"loss of signal" **and** a comparison with the previous week (`backends/<y>.md`). "No data = OK", the right default for the burn rate, is wrong for a monitor that looks at the volume itself.
- **Grafana-managed:** return the expected volume, not the current one, which is 0 and would never pass `$A > 0` (`templates/alert-rules.grafana.yaml`).

## 5. Severity and noise

- `stopped`, `all_failing`, `no_outcome`, `slow` and `backlog` of a critical journey: **page**. They do not depend on the SLO target, so a provisional SLO does not turn them into tickets. Show the user which ones will wake someone up before applying.
- `stuck`, `divergence` and `degraded`: ticket by default. Page when the user says money or customers are being hurt now.
- `dependency`: ticket, because it is the cause and `all_failing` already pages. Page if a fallback hides the failure from users.
- `telemetry`: ticket if the `stopped` alert exists (it pages in the same situation); otherwise page.
- One incident fires several of them: group by `journey` in the notification (`ALR-05`).

## 6. Prove it with a real failure

The rule tests prove the logic; the drill proves the whole path: metric, scrape, rule, notification. Offer it after the alerts are ready.

1. **Where:** local stack or test environment. **Never production**, and a shared environment only with its owner's OK. Show the commands and wait for confirmation before injecting.
2. **Rules for the drill:** a copy outside the project's `alerts/`, with short windows (`[15s]`–`[1m]`), a short `for`, a 2–5 s scrape, and `journey:<name>:expected_requests:increase10m` replaced by `vector(100)`, since the test environment has no week of history. The labels, metrics and structure stay the same.
3. **Generate traffic** on the journey during the whole drill, except in `stopped`.
4. **Run**, one case at a time:

   ```bash
   python scripts/alert_drill.py --alert CheckoutAllFailing --alertmanager http://localhost:9093 \
     --inject "docker compose stop payments" --restore "docker compose start payments"   # dry-run; --apply injects
   ```

| Case | How to cause it |
|---|---|
| `stopped` | stop the traffic generator; for a consumer, pause it with messages in the queue |
| `all_failing`, `dependency` | stop the critical dependency |
| `no_outcome` | dependency answering "declined" to everything (WireMock) |
| `slow` | latency above the client's timeout (Toxiproxy) |
| `backlog` | stop the consumer and keep producing |
| `stuck` | stop the step that moves the record forward, and wait past the deadline (shorten it in the drill's copy) |
| `divergence` | in test data, leave a paid order unconfirmed |
| `degraded` | dependency declining part of the calls (WireMock) |
| `telemetry` | stop the service, or block `/metrics` or the Collector |

The script talks to Prometheus and Alertmanager. With Grafana-managed alerts, follow the same sequence by hand and look at the alert's state in the UI. To inject more elaborate failures and **fix the service's behavior**, use the `resilience` skill; here the only question is whether someone is told.

Record in the runbook's history: date, case, time until it fired, who received it. An alert that did not fire is a finding, not a problem with the drill.

## 7. Anti-patterns

Details in `anti-patterns.md`: `MET-12` (critical journey without a metric), `SLO-08` (journeys chosen without the user), `ALR-12` (no zero alert), `ALR-13` (extreme failure uncovered), `ALR-14` (failure case alert without tests).
