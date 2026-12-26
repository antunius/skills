# Select first, then run

Read at the start of every task. Goal: the user makes the few choices that are theirs by **selecting options**, all at once, and then the skill runs to the end without stopping.

## 1. Is the question useful?

It goes in only if it passes all three:

1. **The answers lead to different deliverables.** If the work is the same either way, do not ask.
2. **Nothing else answers it:** the code, the request, the history in the backend, or what is saved in `observability/`.
3. **The person knows it on the spot.** Something they would have to look up or calculate is a pending item, not a question.

A question that fails uses the skill's default, said in one line of the final answer. **If none passes, there is no card: run.** Never add a question to fill the card.

## 2. What to select in each mode

| Mode | Select | When it is left out | Saved in |
|---|---|---|---|
| no mode, vague request | what hurts most (`SKILL.md`, "Select first") | the request names a deliverable | — |
| `alerts` | critical journeys (several) · when zero traffic is normal | journeys confirmed; history in the backend shows the quiet hours | `critical-journeys.yaml` |
| `runbook` | which alerts (several) · which mitigations really exist (several) | one alert named, or only one missing; mitigation documented in the repository | the runbook |
| `slo`, `plan` | critical journeys (several) | journeys confirmed | `critical-journeys.yaml` |
| `dashboard` | technical or business | the request says it | — |
| `dashboard business` | which flow · then, in a second card, its steps and what counts as success | flow confirmed in `business-flows.yaml` | `business-flows.yaml` |
| `debug` | since when | the request, the alert or the metrics say it | — |
| `incident`, afterwards | who noticed first · how long it took | the notes or the telemetry say it | the postmortem |
| `ready` | schedule with a backup · test page received · rollback done · drill done | answered less than 180 days ago | `readiness.yaml` |
| `audit`, `instrument`, `oncall` | **nothing** | always | — |

**Defaults that are not asked:** target of the SLO (from the history, or provisional), error budget policy, probable causes in a runbook (from the code and past incidents), Collector topology, signals, period (28 days). Owner, channel and escalation come from the project; if they are not there, they are pending items. What the mode creates is in `SKILL.md`: do not ask for permission to do what was asked.

## 3. How to show it

1. **Look first.** Quick, read-only: stack, telemetry, `observability/`; in `ready`, run the script. Create no file.
2. **Say what you already know**, in 2–3 short lines, with the source: what exists, not what is wrong with it. A finding that supports or weakens an option goes in that option. Saved answers appear here ("critical journeys: place-order and order-confirmation, confirmed") and are not asked again. If the code contradicts one, ask only about that.
3. **Show the card**, with the question tool of the environment (`AskUserQuestion` in Claude Code):
   - **Only selection.** 2–4 options per question, drawn from this project. No open question, **not even an optional one** ("paste the command if you have it"): a command, link or contact that the project does not have becomes a pending item in the deliverable. The tool already has a field for whoever wants to write something else.
   - **Each option says what it changes**, or why it is there: "Place an order — `POST /orders`: without it there is no sale".
   - **The recommended one comes first** and is marked, with the reason. When several can be selected, mark each one you recommend.
   - **A fact only the person knows has "I don't know"** and no recommendation: a suggested fact becomes a false one.
   - **All together**, up to 4 questions. A second card only if its options depend on the first.
   - More than 4 candidates: list them all in the text above and put the most important in the card. Say what was left out.
4. **Without that tool, or if it fails,** write the same options in the answer and wait:

   > **1. Which journeys are critical?** (several)
   > a) Place an order (recommended) — `POST /orders`: without it there is no sale
   > b) Order confirmation (recommended) — consumer of `orders.created`: the customer waits for the e-mail
   > c) Product list — `GET /products`: annoying, but it does not stop the sale
   >
   > **2. When is it normal to have no traffic?**
   > a) Never — the zero alert is valid at any time
   > b) At night — compared with the same hour of other days
   >
   > Reply with the codes, for example `1ab 2b`.

5. **Run.** The selection confirms the scope; do not ask "shall I proceed?". A doubt that appears later becomes an assumption, listed at the end. Save the answers where the table says, with `confirmed: true` where the file has it.

"I don't know" about a choice: use the recommended option with `confirmed: false`. About a fact: not verified, never OK.

## 4. When there is no card

- a quick or conceptual question;
- an incident happening now: act, one short question only if the next step depends on it;
- the user said to decide alone, or nobody can answer (CI): choose, record `confirmed: false`, and list the choice first among the pending decisions.

## 5. What still needs a yes at that moment

The card does not authorize what nobody has seen yet: applying to Grafana or another external system (after the dry-run), injecting a failure (`alert_drill.py`), and changing application code that the request did not ask to change.
