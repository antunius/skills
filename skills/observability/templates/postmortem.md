# Postmortem: <what users could not do>

| | |
|---|---|
| **Date** | <YYYY-MM-DD> |
| **Severity** | <SEV1 \| SEV2 \| SEV3> |
| **Service** | <service> |
| **Journey** | <critical journey> |
| **Detected by** | <alert \| person \| customer> |
| **Began → detected** | <duration> |
| **Detected → mitigated** | <duration> |
| **Status** | <draft \| reviewed> |

## Summary

<Three sentences for someone who was not there: what stopped, why, and what made it work again.>

## Impact

<Numbers from the telemetry, each with its query or link: failed requests, orders not created, users affected, error budget consumed. What could not be measured is written as "not measured".>

## Timeline (<time zone>)

| Time | What | Source |
|---|---|---|
| <HH:MM> | <it began> | <metric> |
| <HH:MM> | <someone noticed> | <alert, message, ticket> |
| <HH:MM> | <mitigated> | <metric back to normal> |

## Causes

- **Trigger:** <what changed at that moment>
- **Why it became an incident:** <the conditions that were already there; keep asking why until the answer is something the team can change>

## Detection

- **Who noticed first, and how long it took:** <…>
- **Which alert should have fired, and why it did not (or fired late):** <…>
- **Did the runbook and its checks lead to the cause?** <…>

## Coverage of the flow

<!-- Every step of the affected flow, before the actions below. What is missing becomes an action. -->

| Step | Metric that shows this failure | SLO | Alert | Would it have fired? |
|---|---|---|---|---|
| <endpoint, call, queue or outcome> | <metric \| none> | <slo \| —> | <alert \| none> | <yes, in N min \| no \| not verified> |

## Why nothing caught it before

<!-- One row per barrier; the outcomes are in incidents.md §5. Delete the resilience row if the cause is not a dependency failure, concurrency, duplication or consistency. -->

| Barrier | Outcome | Evidence | What changes |
|---|---|---|---|
| Tests and CI | <not run \| missing input \| ignored \| rule failed \| no rule \| out of reach \| caught \| not verified> | <file, command and its output> | <action below, or "nothing", with the reason> |
| `observability` audit and lints | <…> | <…> | <…> |
| `resilience` audit | <…> | <…> | <…> |
| Alerts | <…> | <coverage table above> | <…> |

## Lessons

- **Went well:** <…>
- **Went badly:** <…>
- **We were lucky:** <what could have made it worse and did not>

## Actions

<!-- Owner: a person or a team that accepted it. Done when: something anyone can check. Changes: the file or component. -->

| Action | Type | Owner | Priority | Done when | Changes | Status |
|---|---|---|---|---|---|---|
| <verb + what> | <detect \| mitigate \| prevent> | <owner> | <P1 \| P2 \| P3> | <checkable result> | <observability/alerts/…, slo/…, runbooks/…, code> | <open \| done> |

## For the other services

<Would the same happen elsewhere? If so, the question to add to `extra` in readiness.yaml.>
