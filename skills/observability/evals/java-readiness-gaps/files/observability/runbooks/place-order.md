# Runbook: PlaceOrderErrorBudgetBurnFast

| | |
|---|---|
| **Alert** | `PlaceOrderErrorBudgetBurnFast` (rule in `observability/alerts/<file>`) |
| **Severity** | <page \| ticket> |
| **Owner** | <team> · rotation: <link to the on-call schedule> |
| **Related SLO** | <`observability/slo/<journey>.yaml`> — target <99.5%> over 28 days |
| **Dashboard** | <link> |
| **Last reviewed** | <YYYY-MM-DD> by <name> |

## What it means

<One sentence for someone who has never seen this alert. E.g. "Checkout has been failing for more than 7% of requests
for at least 1 hour and is still failing in the last 5 minutes — at this pace, the month's error budget runs out in ~2 days.">

## User impact

<Who is affected and how. E.g. "Customers cannot complete purchases; some see a 500 error at payment.">

## First checks (5 minutes)

Run them all at once: `python scripts/investigate.py --alert PlaceOrderErrorBudgetBurnFast --prometheus <url>` (hypotheses in `<this runbook>.checks.yaml`). Then, by hand:

1. **Service dashboard** (<link>): is the error rate from a single `error.type` or several? Did it start together with a deploy (blue annotation)?
2. **Dependencies** ("Outbound dependencies" row): any critical dependency with errors or high latency?
3. **Example traces** (<link to Explore/Tempo filtered by `status=error` and route>): where does the error originate?
4. **Logs** (<link filtered by `service_name` + `severity=ERROR`>): predominant message and `error.type`.

## Common hypotheses → action

| Signal | Probable cause | Action |
|---|---|---|
| Started with a deploy | regression | rollback (<command/link>) |
| `error.type` = `503` from dependency X | X down or degraded | check the status of X; enable fallback/flag <name> |
| `error.type` = `timeout` + high database latency | saturated database | check the database dashboard; <action> |
| Only one `tenant.tier`/region | localized problem | <action> |

## Mitigation

- <Rollback: command or pipeline link>
- <Turn off feature flag: name and where>
- <Scale replicas / failover: command>

## Escalation

- No improvement in <15> minutes → <secondary / dependency's team / manager>.
- Incident with broad impact → <incident process, channel>.

## History

| Date | Cause | Action | Postmortem |
|---|---|---|---|
| <YYYY-MM-DD> | <…> | <…> | <link> |
