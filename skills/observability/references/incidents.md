# Incidents: during and after

Read in the `incident` mode. Two situations, two jobs: **during**, restore the service and keep everybody on the same page; **after**, make the telemetry and the system better than they were. Start by finding out which one it is. In both, and in any other mode where an incident comes up, §4 applies. A bug or regression that **reached production** without being detected gets §4 and §5, even if nobody called it an incident.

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

## 5. Why nothing caught it before

§4 asks whether an alert would have fired. This section asks about everything that came earlier, **including this skill**: it exists to point out this kind of problem, so when one gets through, it has to say why.

**When:** a bug or regression reached production, or the user asks "why did we not catch this?". A bug still in development does not count: fix it, nothing else. **Proportion:** without impact on users, the answer is the table and the actions, in a few lines, with no postmortem file.

Go through each barrier: tests and CI, the audit and lints of this skill, the audit of `resilience`, the alerts (from §4). Give each one **one** outcome, with evidence:

| Outcome | It means | What changes |
|---|---|---|
| `not run` | nobody ran it on this code, or the installed version was old | run it where it cannot be forgotten (CI, `ready`); update the skill. Write the command and where it goes. **No new rule** |
| `missing input` | it ran, without the folder, the file or the confirmed journey it needed | the input: scope, `critical-journeys.yaml`, `/metrics` |
| `ignored` | it pointed this out and nobody acted | owner and date for that finding. **No new rule** |
| `rule failed` | the rule exists, had the input and stayed silent | fix of the rule, in the skill's repository |
| `no rule` | everything was there and nothing checks this | new rule, in the skill's repository |
| `out of reach` | static analysis or telemetry cannot see it | say which barrier should: a test, a type, a canary, a review |
| `caught` | it worked | nothing |

**Judge the barrier by this problem only,** with one question for each finding: *if someone had done exactly what it asks, would this problem have been prevented, or noticed much sooner?*

- **Yes** (it asked for an alert for `slow`, and what happened was slowness): the check exists. The outcome is `not run`, `missing input` or `ignored`, never `no rule`. It does not have to name the line with the defect: this skill's job is to make the failure visible, and finding the bug in the code belongs to the tests and the review.
- **No, it is only about the same alert, metric or file** (the alert had no runbook, and the problem is its threshold): it does not count. The barrier was silent about this problem: `rule failed` or `no rule`. Do not use a side finding to say that the team was warned; this skill admits its own gap.
- **Another gap** you noticed on the way did not let this problem through: leave it out of the table and do not draft a rule for it.

What could not be checked is `not verified`, with the reason. It is never one of the outcomes above.

**How to find out, instead of guessing:**

1. **Was it run?** Look in `observability/audits/`, the CI files and `resilience/audit.md`. No trace is `not run`; say where you looked, because someone may have run it without saving.
2. **Did it point this out?** Search the reports for the metric, alert, endpoint or file of the problem.
3. **Would it point it out today?** Always answer this one before choosing the outcome of this skill's barrier, even if an old report mentions the alert or the metric. Run the lints on the code **as it was before the fix**, without touching the working tree:
   `mkdir <tmp> && git archive <commit before the fix> | tar -x -C <tmp>`, then `lint_rules.py <tmp> --summary` (the whole project: journeys and alerts may be in different folders) and `lint_metrics.py --scan <tmp>/src --inventory`. If the problem is still in the code, run them on it **before** changing anything.
   Then read the output in this order, before writing any conclusion:
   - which `failure_case` of `critical-journeys.md` §3 is this problem (`stopped`, `all_failing`, `no_outcome`, `slow`, `dependency`, `backlog`, `telemetry`, `stuck`, `divergence`, `degraded`)? Is there an `ALR-12` or `ALR-13` for **that case** in that journey? If so, the lint does point it out;
   - no journeys file, so the lint could not check the cases: `missing input`;
   - none of the cases fits, or its alert exists and does not work: look for another finding that passes the question above.

   A finding now and none in the report: the version was old or the input was missing. Silence now: `rule failed` if `anti-patterns.md` has the ID, `no rule` if it does not.
4. **Dependency failure, concurrency, duplication or consistency:** that barrier belongs to the `resilience` skill. Hand over the commit before the fix, for it to say why its audit was silent (its `references/missed-failures.md`) and to leave the regression test. Not installed: `not verified`.

**`not run` has one fix: run it without depending on anybody's memory.** Without it, the correction covers this case and the next one gets through the same way, so it is always among the actions of the answer. The CI does not see the skill installed on somebody's machine; it takes the scripts from the public repository, pinned to a commit:

```yaml
- uses: actions/checkout@v4
  with: {repository: antunius/skills, ref: <full commit SHA>, path: .skills}
- run: python3 .skills/skills/observability/scripts/lint_rules.py observability monitoring   # the project's folders, never "."
```

It exits with 1 if there is an error. If there are old findings, start with `continue-on-error: true` and a date to remove it. Another CI: the same two steps with `git clone` and `git checkout <SHA>`.

**Where the result goes:**

- **In the project:** the table, the missing metric or alert (§4) and a **regression test** that fails with the problem and passes without it: a unit or integration test for the code, a `promtool` test for the rule. Like everything else in §4, they wait for the yes.
- **In the skill's repository, only for `rule failed` and `no rule`:** write a draft from `templates/skill-gap.md` and show it. It becomes an issue in `antunius/skills` only after an explicit yes to that text. The repository is **public**: the example is synthetic, without code, names or data of the project or the incident.
- **Never edit the installed skill** (its scripts, references or evals). `update-skills` sees an edited copy as modified and stops updating it, and the rule would be lost for everybody else.

## 6. Without blame

People acted on what they knew at the time. Write what the system allowed, not who did it: "the deploy went out without the migration, and nothing checked it", not "X forgot the migration" (`INC-03`). Use roles, not names. "Human error" is never the cause: ask why the mistake was easy to make and hard to notice. Where there is blame, people hide facts, and the next incident comes without warning.

## 7. Actions

The postmortem exists for them. Each action has:

- **an owner who accepted it** and a **priority** (`INC-01`). The skill proposes; the user assigns. Without an answer, leave it empty and list it as pending;
- a **result anyone can check**: "the alert `CheckoutAllFailing` fires in the drill", not "improve monitoring";
- **what it changes**: the alert, the SLO, the runbook, the `checks.yaml`, the code.

Cover the three types: **detect** sooner, **mitigate** faster, **prevent**. For the first two, say how much time the action takes off, with the source: "detection from 50 min to about 5, by the backtest". Without a backtest, write "estimated". A few that will be done are worth more than fifteen that will not. "Be more careful" and "train the team" are not actions.

| The postmortem says | Action in this skill |
|---|---|
| a customer noticed first (`INC-02`) | new alert or SLO for that journey, with a test that reproduces the incident |
| the alert was late | another window or `failure_case`; backtest with the date of the incident |
| the alert was ignored | `oncall` mode |
| it took long to find the cause | new item in `checks.yaml`, proven with `--at <moment of the incident>` |
| a number could not be measured | `instrument` mode |
| a check was not run, or was ignored (§5) | the check in CI, or an owner and a date for the finding |
| other services have the same risk | question in `extra` of `readiness.yaml` |

With the user's yes, create those that belong to observability right away, in the corresponding mode. **Prove it with the incident itself:** `--backtest` and `--at` over the day it happened show whether the new alert and the new check would have caught it. Add the line to the runbook's history.

**Are we getting better?** `lint_rules.py observability/ --summary` prints one row per postmortem, by date: who detected it, began → detected and detected → mitigated. Compare incidents of the same journey; with fewer than about five, talk about each one and not about an average.

## 8. Files

- `observability/incidents/YYYY-MM-DD-<name>.md`: the postmortem. The live document may become its draft.
- `python scripts/lint_rules.py observability/`: actions without an owner or a priority (`INC-01`), customer noticed first and nothing changed in the detection (`INC-02`), no explanation of why nothing caught it before (`INC-04`).
- `observability/incidents/YYYY-MM-DD-<name>.skill-gap.md`: draft of the issue for the skill's repository, when there is one.
- No customer data, tokens or personal names: the file is versioned.
