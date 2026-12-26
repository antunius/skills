# On call: are the alerts worth it?

Read in the `oncall` mode, when someone complains about noise, and before turning on a new page. An alert is a claim: "something is wrong and a person must act now". This reference measures how often that claim was true.

## 1. What to measure

| Question | Where the answer is |
|---|---|
| How many times was someone interrupted? | incidents per shift, from the alert history |
| At what time, and for how long? | the same history |
| Was the alert **accurate**: was there a real problem? | only the person who was on call knows |
| Did someone have to **act**? | only the person who was on call knows |

- **Count incidents, not notifications.** Three alerts of the same journey within 10 minutes are one interruption. Ten pods failing together are one too.
- **Limit: 2 incidents per 12-hour shift.** Investigating, mitigating and writing down one incident takes hours; above two there is no time left to fix the causes, and the load feeds itself. It is a default: the team may agree on another number (`--limit`). With a weekly rotation, keep measuring in 12-hour blocks.
- **An alert must be accurate and actionable.** Accurate without action is information, so it does not wake anyone up. Inaccurate is a broken condition.
- **It measures the alert, never the person.** No names in the log, no ranking of who answers faster. People stop answering honestly when the answer is used against them, and then there is no data.

## 2. Review

1. **Find the history.** `ALERTS` exists in Prometheus and in the Mimir ruler. Grafana-managed alerts need the state history written to Prometheus (`backends/prometheus-grafana.md` §5.2). Datadog, CloudWatch and others keep the history in their own tool: ask for an export and build the same table by hand.
   **Without access, say what is missing and hand over the command. Do not estimate the load from the rules.**
2. **Run it:**

   ```bash
   python scripts/alert_review.py --prometheus <url> --days 28 --timezone <zone> \
     --rules observability/ --log observability/oncall-log.yaml
   ```

   Use `--selector 'team="payments",env="production"'` in a shared Prometheus. Check the "data for N% of it" line before concluding anything: a short retention looks like a quiet month.
3. **Ask nothing.** The history shows how often, how long and at what time; it does not show whether the problem was real or whether someone acted, and few people remember it weeks later. If the team keeps `observability/oncall-log.yaml` (template of the same name, filled in at the handoff), the script uses it. Without it, say that this is not known and stop at "possible noise".
4. **Show the verdicts with the evidence** and propose the changes. **Change no rule in this mode:** with the user's yes, go on in the `alerts` mode.

| Evidence | Verdict |
|---|---|
| accurate, and someone acted | keep |
| accurate, nobody ever acts (`ALR-15`) | downgrade: page → ticket, ticket → info or delete |
| inaccurate most of the time | fix the condition, or delete |
| 3 or more firings within an hour (`ALR-03`) | `for`, longer window, hysteresis |
| always fires together with others (`ALR-05`) | group or inhibit; keep the one that shows the symptom |
| never fired | keep if a test or a drill proves it; otherwise prove it |
| repeated and short, or flapping, without answers in the log | possible noise: tune or group it, never delete; silence is not evidence that it is useless |
| fired a few times, without answers in the log | keep |

**Limits of the verdict:**
- Noise alone never deletes an alert: it takes at least two human answers.
- An alert of a critical journey or an SLO burn rate is **never** deleted or downgraded here, only tuned. Without it `ALR-11`, `ALR-12` or `ALR-13` come back. If nobody acts on it, the threshold, the volume or the journey itself is wrong.
- Raising a threshold only to get quiet hides the problem. First find out what makes it fire.

**Above the limit?** The next work of the team is stability, not features: fix the causes of the incidents that repeat. Say so in the report, with the shifts and the alerts that caused it.

## 3. Handoff

At the end of the shift: `python scripts/alert_review.py --prometheus <url> --handoff 12h --rules observability/ --log observability/oncall-log.yaml`. It lists what is still firing, what fired and resolved, and which pages nobody answered. The person adds what no metric shows: changes half done, silences that expire, what to watch. Template: `templates/oncall-handoff.md`.

This is the moment to fill in `oncall-log.yaml` (real problem? did someone act?), while whoever was on call still remembers. It is what later turns "possible noise" into a decision.

## 4. Before turning on a new page

A page that was never proven will teach people to ignore it in its first week (`ALR-16`). In this order:

1. **Rule tests:** fires and does not fire (`alerting.md` §13).
2. **Backtest** over the history, to see how many times it would have woken someone up:

   ```bash
   python scripts/alert_review.py --prometheus <url> --days 28 --backtest observability/alerts [--alert <name>]
   ```

   Compare the dates with the real incidents: did it catch them? How many of the others would have been false?
   `not evaluated` is **not** zero: the metric has no history, the server refused the query, or a recording rule is filtered by label.
3. **Trial**, when there is less than a week of history: `severity: ticket` for about a week, then promote it if every firing was accurate and actionable. Note the date of the decision in the runbook.

**Exception:** `failure_case` alerts of a critical journey go in as pages at once, because they guard a total failure and already require both tests (`ALR-14`). Waiting a week there costs more than one false page.

## 5. Report

- Period, share of it with data, and time zone.
- Incidents, shifts over the limit, and share of firings outside working hours.
- One row per alert, with the verdict and the evidence.
- Up to three changes, the ones that remove the most interruptions first.
- What was not measured, and why.
