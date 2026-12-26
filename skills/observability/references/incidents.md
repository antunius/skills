# Incidents: during and after

Read in the `incident` mode. Two situations, two jobs: **during**, restore the service and keep everybody on the same page; **after**, make the telemetry and the system better than they were. Start by finding out which one it is. In both, and in any other mode where an incident comes up, §4 applies.

## 1. When it is an incident

`observability/incident-policy.yaml` (template of the same name) says when to declare, the severities and which of them require a postmortem.

- **The severity comes from the impact on the critical journeys** (`critical-journeys.yaml`), not from the technical cause. "The database restarted" has no severity; "nobody can pay" does.
- **The user decides the severities.** Propose them with the project's own journeys as examples, ask, and only then write `confirmed: true`. During an incident, do not stop to define a policy: use the proposal, say so, and confirm it afterwards.
- **Declare early.** The cost of a false declaration is five minutes; the cost of a late one is several people working in parallel without knowing about each other.

## 2. During

**Mitigate before finding the cause.** Rollback, flag, failover or shedding load first: the cause can wait, the users cannot. Keep the evidence (traces, logs, a heap dump) before restarting something, if it costs seconds.

1. **Impact in one sentence**, with the number: which journey, how many, since when.
2. **Roles.** One person may hold several, but each one has a name:
   - **Command:** coordinates and decides. Does not investigate if there is someone else to do it.
   - **Operations:** the **only** one who changes the system. Two people changing things at the same time hide which change worked.
   - **Communication:** tells everybody else, at the interval of the severity, even if the news is "nothing new".
3. **One live document** (`templates/incident.md`): hypotheses with evidence, timeline, changes to undo. Whoever arrives reads it instead of interrupting.
4. **Investigate:** `scripts/investigate.py --alert <name> --prometheus <url>`, then the `debug` method. Every hypothesis has a signal that confirms or rules it out.
5. **Close** when the journey's metric is back to normal, not when the fix was applied. List the changes to undo.

**What the skill does and does not do.** It reads telemetry, keeps the document, proposes the next step and drafts the messages. It does **not** change the system, send a message or publish a status without an explicit yes to that action. In a hurry, be brief: the next step first, the explanation after.

## 3. After: collecting the facts

- **Within a few days**, while people remember. Severities that require it are in the policy. A near miss (it was stopped by luck) deserves one too.
- **The telemetry gives:** when it began and ended, how many requests failed, error budget consumed, deploys near the start, when each alert fired (`alert_review.py`). Quote the query or the link.
- **Only people give:** who noticed first, what they thought at the time, why they chose that action, what was confusing. **Never fill it in with what seems likely**: a plausible invention in a postmortem becomes the official history.
- What nobody knows is written as "not known" or "not measured". A metric that would have answered is an action.

Two questions are mandatory, because they are the ones that improve the alerts:

1. **Who noticed first: an alert, a person or a customer?**
2. **How long from the beginning until someone noticed?**

If neither the notes nor the telemetry answer them, show both in one card to select (`intake.md` §3): alert, someone of the team, customer, I don't know; and ranges of time. Everything else that is missing is written as "not known" and listed for the team to fill in.

If it was not an alert, the detection failed, even if the fix was quick. Find out which alert should have fired and why it did not: it did not exist, wrong threshold, minimum volume, wrong route, or it fired and was ignored (`oncall.md`).

## 4. Coverage of the affected flow: always

**Whenever an incident is mentioned, in any mode and even in passing** ("last week the checkout went down", an incident in a README, a ticket or a runbook history), check whether the flow it hit is covered, and propose what is missing. An incident is the best evidence there is of what the telemetry has to see; a flow that failed once and is still blind will fail again unnoticed.

1. **Find the flow** in the code: entry point, each step, dependencies called, queues, and the outcome the user waits for (`coverage.md`). Is it in `critical-journeys.yaml`? If not, propose adding it.
2. **Fill in the table**, reading the code, the rules and the dashboards:

   | Step of the flow | Metric that shows this failure | SLO | Alert | Would it have fired in this incident? |
   |---|---|---|---|---|
   | POST /checkout | `http_server_request_duration_seconds` by route and `error_type` | checkout-availability | CheckoutErrorBudgetBurnFast | yes, in about 5 min |
   | payment refused with HTTP 200 | **none** | — | **none** | no |

   - **Metric:** the one that would have changed in this incident, not just any metric of the service. An error swallowed by a `catch`, or a failure answered with 200, needs its own metric.
   - **Alert:** the incident is one of the extreme failures of `critical-journeys.md` §3; check that case first, then the others of the same flow.
   - **Last column:** `alert_review.py --backtest` over the day it happened. Without access or history, reason from the rule and write "not verified".
3. **Propose what is missing, concretely:** name, type, labels and place in the code of each metric; expression, severity, `failure_case` and tests of each alert. Metrics come first: an alert on a metric that does not exist never fires.
4. **One yes covers the package.** Then create the metrics (`instrument`) and see them coming out, then the alerts (`alerts`), with runbook and checks. Without the yes, they stay as proposed actions.

**Proportion:** during an incident, this waits until the service is back; write it down as pending. In another mode, do what was asked first and add the table at the end, short. If everything is covered, one line says so, with the names.

## 5. Without blame

People acted on what they knew at the time. Write what the system allowed, not who did it: "the deploy went out without the migration, and nothing checked it", not "X forgot the migration" (`INC-03`). Use roles, not names. "Human error" is never the cause: ask why the mistake was easy to make and hard to notice. Where there is blame, people hide facts, and the next incident comes without warning.

## 6. Actions

The postmortem exists for them. Each action has:

- **an owner who accepted it** and a **priority** (`INC-01`). The skill proposes; the user assigns. Without an answer, leave it empty and list it as pending;
- a **result anyone can check**: "the alert `CheckoutAllFailing` fires in the drill", not "improve monitoring";
- **what it changes**: the alert, the SLO, the runbook, the `checks.yaml`, the code.

Cover the three types: **detect** sooner, **mitigate** faster, **prevent**. A few that will be done are worth more than fifteen that will not. "Be more careful" and "train the team" are not actions.

| The postmortem says | Action in this skill |
|---|---|
| a customer noticed first (`INC-02`) | new alert or SLO for that journey, with a test that reproduces the incident |
| the alert was late | another window or `failure_case`; backtest with the date of the incident |
| the alert was ignored | `oncall` mode |
| it took long to find the cause | new item in `checks.yaml`, proven with `--at <moment of the incident>` |
| a number could not be measured | `instrument` mode |
| other services have the same risk | question in `extra` of `readiness.yaml` |

With the user's yes, create those that belong to observability right away, in the corresponding mode. **Prove it with the incident itself:** `--backtest` and `--at` over the day it happened show whether the new alert and the new check would have caught it. Add the line to the runbook's history.

## 7. Files

- `observability/incidents/YYYY-MM-DD-<name>.md`: the postmortem. The live document may become its draft.
- `python scripts/lint_rules.py observability/`: actions without an owner or a priority (`INC-01`), customer noticed first and nothing changed in the detection (`INC-02`).
- No customer data, tokens or personal names: the file is versioned.
