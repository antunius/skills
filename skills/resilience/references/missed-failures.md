# A failure reached production and the audit did not point it out

Read when a dependency failure, concurrency, duplication or consistency problem **reached production**, or when someone asks "why did the audit not catch this?". This skill exists to find that kind of failure, so it has to say why it did not, and leave a test that catches the next one.

**Scope.** Only this skill's barrier: its audit, its scan and its tests. Timeline, detection and mitigation times, alerts and the postmortem belong to the `observability` skill (`incident` mode); if it asked for this analysis, return the outcome and the evidence to it. A bug still in development does not count: go straight to `fix`.

## 1. Say why the audit was silent

**Before changing any code**, in this order:

1. **Was it run?** Look for `resilience/audit.md`, `resilience/state.json`, `resilience/experiments/`, scenarios and the CI files. No trace is `not run`; say where you looked, because someone may have run it without saving.
2. **Did it point this out?** Search the report for the endpoint, client, listener or file of the failure.
3. **Would it point it out today?** Always answer this one, even if there is an old report. Run the scan on the code **as it was before the fix**, without touching the working tree:
   `mkdir <tmp> && git archive <commit before the fix> | tar -x -C <tmp>`, then `scan_risks.py <tmp>`, and again with `--flows` and with `--failure-points`. If the failure is still in the code, run it there directly.
4. **For each finding near the failure, one question:** *if someone had done exactly what it asks, would this failure have been prevented?*
   - **Yes:** the check exists. The outcome is `not run`, `missing input` or `ignored`, never `no rule`.
   - **No, it is only about the same class, client or endpoint** (it asked for backoff, and the problem is a missing timeout): it does not count. The scan was silent about this failure. Do not use a side finding to say that the team was warned; this skill admits its own gap.

Then give **one** outcome, with the file or the command output that proves it:

| Outcome | It means | What changes |
|---|---|---|
| `not run` | nobody ran it on this code, or the installed version was old | the scan in the CI (§3), and the skill updated. **No new rule** |
| `missing input` | it ran without the module, the configuration or the flow | the scope, or the flow in `resilience/flows/` |
| `ignored` | it pointed this out and nobody acted | owner and date for that finding. **No new rule** |
| `rule failed` | there is a `RES-*` rule for this, it had the input and stayed silent | fix of the rule, in the skill's repository (§4) |
| `no rule` | nothing in the scan or in `references/faults/` covers this | new rule, in the skill's repository (§4) |
| `out of reach` | the scan does not follow it: reflection, aspects, code inside libraries, behavior of the partner | say which experiment or test shows it |

What could not be checked is `not verified`, with the reason. Another gap you notice on the way did not cause this failure: leave it out of the outcome.

## 2. Leave the regression test

1. `inject`: reproduce the trigger, and confirm that the symptom is the one seen in production, not a similar one.
2. `fix`: the test fails before the fix, for the same reason, and passes after.
3. `verify`: same scenario, before and after. The scenario or the test stays in the CI, and is registered (`references/returning.md`, "Saving").

The test checks the **invariant of the business** at the destination (at most one charge per order), with the failure in the middle, and not only that a method was called or a header was sent. If it cannot be run here, deliver it and say so.

## 3. `not run`: do not depend on anybody's memory

Without this, the fix covers this case and the next one gets through the same way, so it is always among the actions of the answer. The CI does not see the skill installed on somebody's machine; it takes the scripts from the public repository, pinned to a commit:

```yaml
- uses: actions/checkout@v4
  with: {repository: antunius/skills, ref: <full commit SHA>, path: .skills}
- run: python3 .skills/skills/resilience/scripts/scan_risks.py src --fail-on high   # the project's folder, never "."
```

It exits with 1 if there is a finding of that severity. If there are old ones, start with `continue-on-error: true` and a date to remove it. Several modules: one line for each `src`.

## 4. `rule failed` or `no rule`: the gap is in the skill

Write a draft from `templates/skill-gap.md`, next to the experiment (`resilience/experiments/YYYY-MM-DD-<name>.skill-gap.md`), and show it. It becomes an issue in `antunius/skills` only after an explicit yes to that text. The repository is **public**: the example is synthetic, without code, names or data of the project or the incident.

**Never edit the installed skill** (its scripts, references or evals). `update-skills` sees an edited copy as modified and stops updating it, and the rule would be lost for everybody else.
