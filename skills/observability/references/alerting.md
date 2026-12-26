# Alerts and runbooks

Read in the `alerts`, `runbook`, `slo` and `audit` modes. Goal: alerts that wake someone up only when users are being affected and there is an action to take — every alert with an owner and a runbook.

## Contents
1. Principles
2. Severities
3. Burn rate with two windows
4. Cause-based alerts that are still valid
5. Absence alerts
6. Anatomy of a rule
7. Runbook
8. Noise reduction
9. Routing and ownership
10. Hygiene
11. Deploy
12. Health checks and synthetic
13. Testing
14. How to apply
15. Language
16. Incidents
17. Anti-patterns

## 1. Principles

- **Symptom, not cause.** Alert on what users feel (errors, slowness, stale data). CPU at 90% can be healthy; a failing checkout never is.
- Every **page** (an alert that wakes someone up) must be:
  - **actionable** — there is something to do now;
  - **urgent** — it cannot wait for the next business day;
  - **real** — it affects users or will soon.
- No "just so you know" alerts going to on-call. Information goes to a dashboard; the rest becomes a ticket.

## 2. Severities

| Level | Meaning | Examples |
|---|---|---|
| **page** | wakes someone up now | fast burn rate, service down, disk filling up within hours |
| **ticket** | resolve on the next business day | budget being consumed slowly, certificate expiring in 14 days, DLQ with messages |
| **info** | dashboard only, no notification | trends, capacity |

## 3. Burn rate with two windows

The recommended way to alert on an SLO. Each alert requires **both windows** to be above the threshold:

| Burn rate | Long window | Short window | Budget consumed (30-day window) | Action |
|---|---|---|---|---|
| 14.4× | 1h | 5m | 2% | page |
| 6× | 6h | 30m | 5% | page |
| 1× | 3d | 6h | 10% | ticket |

- **Why two windows:** the long one ensures the problem is significant (a 1-minute spike wakes nobody up); the short one makes the alert **turn off soon** after the problem is fixed, instead of staying on for an hour.
- **Formula:** fires when `error_rate(long_window) > B × (1 − SLO)` **and** `error_rate(short_window) > B × (1 − SLO)`, where B is the burn rate of the row. With a 99.9% SLO and B = 14.4: error rate > 1.44% in both windows.
- Budget consumed = `B × long_window ÷ SLO period` (14.4 × 1h ÷ 720h = 2%). With a 28-day window the numbers change little.
- Generate the rules **from `slo.yaml`** (Sloth/Pyrra or the vendor's SLO feature — `slo.md`). Provisional SLO → all of them as tickets.
- The same applies to latency SLIs: "error rate" becomes "proportion of requests above the threshold".

## 4. Cause-based alerts that are still valid

Only when the failure is **imminent and predictable** and does not show in the symptom yet:

| Alert | Condition | Typical severity |
|---|---|---|
| Disk/volume filling up | **forecast** to fill within N hours (linear regression), not a fixed 80% threshold | page if < 4h; ticket if < 3 days |
| TLS certificate expiring | expires in < 14 days / < 3 days | ticket / page |
| Quota or API limit close to exhausted | > 80% of the quota | ticket |
| Consumer lag growing | age of the oldest message above the threshold and rising | page if critical journey |
| DLQ with messages | inflow rate > 0 | ticket (page if high volume) |
| Backup failed | last successful backup > 26h | ticket |
| Connection pool saturated | sustained wait for a connection > 0 | ticket (quickly becomes a symptom) |

## 5. Absence alerts

Silence is the hardest failure mode to notice.

- **A critical journey went to zero** with the service up (`ALR-12`): neither the burn rate nor the telemetry alert sees it. How to tell a failure from a quiet hour, and the other extreme failures: `critical-journeys.md`.
- **Telemetry stopped arriving** (`ALR-09`) from a service that should be emitting (`absent()` or equivalent) → ticket/page depending on criticality.
- **Scheduled job that did not run:** `now − last success > interval × N` (`async-and-batch.md`).
- **Watchdog:** an alert that is **always firing** on purpose, routed to a dead man's switch service; if it **stops** arriving, the alerting pipeline is broken.

## 5.1 Signal source: the service, not the proxy

Every alert about a service uses the metric **the service emits**, filtered by the journey's operation. HAProxy, NGINX, ingress, Envoy/Istio and ALB metrics are not a shortcut for when the service's metric is missing (`ALR-10`): they add up every backend, do not know the route or the `error.type`, and the on-call engineer cannot tell which endpoint broke.

The proxy is valid **only as a complement**, for what the service cannot see:

| Case | Example (native HAProxy exporter) |
|---|---|
| no instance available | `sum(haproxy_backend_active_servers{proxy="checkout"}) == 0` |
| connections refused before reaching the service | `sum(rate(haproxy_backend_connection_errors_total{proxy="checkout"}[5m])) > 0` |

Conditions: label `signal_source: proxy`; a filter for **the service's backend**, never the whole application; not a burn rate; and the equivalent alert on the service's metric exists. If the service went down entirely, the absence alert already covers it.

If the service does not emit the metric the alert needs, stop and say so: propose the instrumentation, and leave the alert pending.

## 6. Anatomy of a rule

```yaml
- alert: CheckoutErrorBudgetBurnFast
  expr: <burn rate 1h AND burn rate 5m above 14.4 × (1 − SLO) AND minimum volume>
  for: 2m
  labels:
    severity: page
    team: payments
    service: checkout
    env: production
  annotations:
    summary: "Checkout consuming the error budget 14x faster than normal"
    description: "Error rate of {{ $value | humanizePercentage }} over the last hour (SLO 99.5%)."
    runbook_url: "https://…/observability/runbooks/checkout-availability.md"
    dashboard_url: "https://…/d/checkout-overview"
```

- `for`: minimum time with the condition true before firing — avoids flapping. Short (1–5 min) for a burn rate page; longer for a ticket.
- `description` with the **current values**, not just "it is high".
- Full template: `templates/alert-rules.yaml`.

## 7. Runbook

One per alert, in `observability/runbooks/`, linked from the rule. Template: `templates/runbook.md`. Every page also gets the first checks as queries, in `<runbook>.checks.yaml` next to it, run by `scripts/investigate.py` (`investigation.md`).

**Mitigations are only the ones that exist.** A rollback, a flag or a scale command comes from the repository or from the user's selection (`intake.md` §2). Otherwise write it under "Pending" and leave the step out: at 3 a.m., a command that does not exist costs more than an empty line.

1. **What it means** — in one sentence, for someone who has never seen the alert.
2. **User impact** — who is affected and how.
3. **First checks** — links to the dashboard, the query, the example trace; what to look at in each one.
4. **Common hypotheses → action** — "if the error is `503` from dependency X → …".
5. **Mitigation** — rollback, turn off a feature flag, scale, failover.
6. **Escalation** — to whom, when.
7. **History** — date, cause and action of each occurrence.
8. **Last review** — date.

## 8. Noise reduction

- **Grouping:** alerts from the same service/incident in a single notification.
- **Inhibition:** a dependency being down suppresses the alerts of the services that depend on it (the database went down → do not send 15 service alerts).
- **Deduplication** across replicas/regions.
- **Scheduled silence** during maintenance; for a recurring window, a mute timing kept as code.
- **`for` and hysteresis** against flapping (on-off).
- **Rate, not count.**
- **Minimum traffic volume — mandatory** in error rate and burn rate alerts: add "and the number of events in the window > N" to the condition (configurable per service). One failed request at 3 a.m. is not "100% errors". The price is silence at low volume, so critical journeys also get the `all_failing` and `stopped` alerts (`critical-journeys.md`).

## 9. Routing and ownership

- The `team` label decides the destination (on-call schedule, channel).
- Every alert has an owning team; **never** send to a generic channel with no owner.
- Escalation defined (primary → secondary → manager).
- **Chat (Teams, Slack, Google Chat)** is for tickets and info, or for a copy of a page — **not** the only destination of a page, because it does not wake anyone up. Microsoft Teams: use **Workflows** webhooks (the Office 365 Connectors were retired); step by step for Grafana in `backends/prometheus-grafana.md`, step 4b. Other backends have their own Teams integration (see `backends/`).
- The skill **generates rules and routing labels**; it only configures routes and schedules (Alertmanager, PagerDuty, Opsgenie, vendor tool) if the project **already has** that tool configured.
- **Opsgenie stops working on 5 April 2027:** if the project uses it, record the migration as a pending decision, and do not start new schedules there.

## 10. Hygiene

Measure it, do not guess: `scripts/alert_review.py` reads the alert history and gives the load per shift and a verdict per alert (`oncall.md`). The two numbers that matter:
- incidents per shift (limit: 2 in 12 hours);
- share of alerts that were accurate **and** led to an action.

Review every quarter and after every incident: **did the alerts detect it before users did?** If not, adjust; if 20 alerts fired, group them.

## 11. Deploy

- Alert (ticket or page depending on volume) when a **new `error.type`** appears after a deploy.
- In a canary, compare the new version with the stable one (error rate and latency by `service.version`) and stop automatically if it gets worse.
- Annotate deploys on dashboards (`dashboards.md`).

## 12. Health checks and synthetic

- **Liveness:** the process is alive and not stuck. **Never checks dependencies** — otherwise the orchestrator restarts every pod when the database goes down, making everything worse.
- **Readiness:** can receive traffic now (warmed up, connected). May check essential dependencies.
- **Dependency check:** a separate endpoint for diagnosis, not for the orchestrator.
- Health checks **are not a page alert** by themselves; the symptom (SLO) is.
- **Synthetic monitoring:** scripted requests from outside (several regions) for critical journeys — detects unavailability even without real traffic and covers low-traffic services (`frontend-mobile.md`). Exclude it from the real-user SLI.

## 13. Testing

- **Rule unit tests:** `promtool test rules` (or the vendor equivalent) with "fires" and "does not fire" cases, including low traffic. Template: `templates/alert-rules.test.yaml`.
- **Staging simulation:** inject the error and confirm the alert fires and turns off.
- **Confirm that the notification arrives** at the right destination.
- **Backtest** every new page over the history (`alert_review.py --backtest`), to see how many times it would have woken someone up. With less than a week of history, start it as a ticket for about a week. Exception: `failure_case` alerts of critical journeys (`oncall.md` §4).

## 14. How to apply

1. **As code (default):** the files in `observability/alerts/` applied by the project's pipeline — Grafana alerting provisioning, Terraform (`grafana_rule_group`, `datadog_monitor`, …) or Prometheus/Mimir/Loki rule files.
2. **Direct API, with confirmation:** `scripts/grafana_apply.py` (or the Grafana MCP, if configured). **Always dry-run first**, show the diff, ask for explicit confirmation, token only through an environment variable, stable UID. Other vendors use Terraform in v1.

Details per backend, including the three forms of alerting in Grafana: `backends/<vendor>.md`. **Grafana:** the complete step by step (rule, contact point, notification policy, file provisioning, Terraform, API and verification) is in `backends/prometheus-grafana.md`, section 5.1.

## 15. Language

Alerts and runbooks follow the project's language; when in doubt, English (the language of on-call tools).

## 16. Incidents

What to do during and after one is in `incidents.md` (`incident` mode). What matters for the alerts: after each incident, record it in the runbook history and answer whether an alert noticed it before the customers did. If not, that is a corrective action.

## 17. Anti-patterns

Details in `anti-patterns.md`: `ALR-01` (page on a cause, e.g. CPU > 80%), `ALR-02` (no runbook or no owner), `ALR-03` (flapping), `ALR-04` (no minimum traffic volume), `ALR-05` (one incident generating dozens of alerts), `ALR-06` (job that did not run without an absence alert), `ALR-07` (legacy Teams webhook), `ALR-08` (page to chat only), `ALR-09` (service without an absence alert), `ALR-10` (alert based on the proxy), `ALR-11` (SLO without a burn rate alert), `ALR-12` to `ALR-14` (extreme failures of a critical journey), `ALR-15` (fires and nobody acts), `ALR-16` (page never proven), `ALR-17` (page without checks that run), `ASY-03` (DLQ without an alert).
