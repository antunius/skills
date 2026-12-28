# Readiness: can the service go on call?

Read in the `ready` mode: before the first production release, before a team takes over a service, and when the service changes a lot (new critical journey, new dependency). It answers one question with evidence: **if this breaks at 3 a.m., does someone find out, and can they fix it?**

## 1. How to run it

1. `python scripts/readiness.py observability/ --service <name>`. It reuses the lints; do not check the same thing again by hand.
2. **The team selects what no file shows**, all in one card (`intake.md` §3), with "yes, tested", "no" and "I don't know" for each: on-call schedule with a backup, test page received, rollback done, drill done, and the `extra` questions. Write the answers to `observability/readiness.yaml` with date and evidence. A "yes" without a date and evidence is not verified: look for them in the project, and otherwise say which one is missing. **Never answer for them**: a schedule linked in the README does not prove that a page arrives.
3. Run it again and deliver the result, with what is missing in the order it should be solved.

| Status | Means |
|---|---|
| `OK` | verified, with the evidence next to it |
| `MISSING` | verified, and it is not there |
| `NOT VERIFIED` | nobody looked, or the answer is older than 180 days. **It counts as pending**, never as OK |
| `RISK ACCEPTED` | missing, with a reason, an owner and a date |

## 2. The result

- **READY:** everything verified.
- **READY WITH RISKS:** what is missing was accepted by someone who answers for it, until a date. When it expires, it is pending again.
- **NOT READY:** say what is missing and which mode creates it. The order that works: `instrument` (metrics) → `slo` → `alerts` (rules, runbooks, checks) → drill → `dashboard`.

Some risks are not accepted, because no date in the future makes up for them: critical journeys, their metric, the zero alert, the owner of the alerts, the schedule and the notification. Without them, nobody finds out or nobody answers.

**The team decides whether to release.** The skill shows the risk; it does not block and does not soften the result.

## 3. What the script does not see

Say it in the answer when it matters, in one line each:

- whether the target of the SLO is right, and whether the runbook's mitigation works (only a drill shows it);
- capacity, load tests, backup and restore, security;
- whether timeouts, retries and fallbacks behave under failure: `resilience` skill.

## 4. The list learns

A postmortem whose cause may exist in other services adds a question to `extra` (`incidents.md` §7), with the incident it came from. Only what caused, or almost caused, serious impact goes in: a long list is answered without reading. Remove a question when a lint or a pipeline starts to check it.

Run it again every six months, or when `extra` changes.
