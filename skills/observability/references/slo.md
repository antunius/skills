# SLI, SLO and error budget

Read in the `slo`, `plan` and `alerts` modes. Goal: SLIs that represent the user experience and an error budget that changes decisions.

## Contents
1. Concepts
2. SLIs from the journeys
3. Where to measure
4. Specification vs implementation
5. Choosing the target
6. Window
7. Low traffic
8. Error budget policy
9. SLO per journey vs per service
10. Format and tools
11. Project without history
12. Review
13. Anti-patterns

## 1. Concepts

- **SLI** (indicator): proportion of good events among valid events. `SLI = good ÷ valid`.
- **SLO** (objective): the target for the SLI over a window. "99.5% of checkout requests successful over 28 days."
- **SLA** (agreement): contract with the customer, with a penalty. Always **looser** than the SLO, to leave room to react.
- **Error budget:** `1 − SLO`. How much can fail without violating the SLO. With 99.5%, 0.5% of the events can be bad.
- **Burn rate:** speed at which the budget is consumed. `burn rate = observed error rate ÷ (1 − SLO)`. A burn rate of 1 consumes the budget exactly at the end of the window; 14.4 consumes it in ~2 days in a 30-day window. Used by the alerts (`alerting.md`).

## 2. SLIs from the journeys

Start with the critical journeys (buy, sign in, search, export) and the critical dependencies marked in `coverage.md`. For each journey, ask "what does the user feel when this gets worse?".

| SLI type | Question | Example |
|---|---|---|
| Availability | did it work? | requests without errors ÷ valid requests |
| Latency | was it fast enough? | requests below 800 ms ÷ valid requests |
| Quality / correctness | was the response good? | responses without fallback ÷ responses |
| Freshness | is the data up to date? | minutes in which the data was less than 10 min old ÷ minutes |
| Coverage / throughput | was everything processed? | records processed ÷ records expected |
| Durability | was the data preserved? | readable objects ÷ objects written |

| System | Typical SLIs |
|---|---|
| Synchronous API | availability + latency |
| Queue worker | end-to-end latency (published → processed) + success rate |
| Data pipeline | freshness + completeness + correctness |
| Frontend | Core Web Vitals at p75 + success of the calls seen by the client (`frontend-mobile.md`) |
| Feature with LLM | time to first token + success rate + minimum quality (`llm.md`) |

## 3. Where to measure

| Point | Sees | Does not see |
|---|---|---|
| Client (RUM, app) | real experience, network included | noise from the user's network/device; needs volume |
| Synthetic | availability from outside, even without traffic | only the scripted paths |
| Load balancer / gateway | all requests, including those the service never saw | application details |
| Server (application) | rich context (route, error) | failures before arriving (DNS, LB, TLS) |

Rule: **the SLI of a service uses the metric the service itself emits**, filtered by the journey's operation. It is the only one that knows the route, the `error.type` and which 4xx is a business answer. Synthetic, RUM and the load balancer **complement** it; they do not replace it.

**HAProxy, ingress, API gateway, service mesh, ALB:** do not use their metrics as the SLI (`SLO-07`), even if they are already in Prometheus and the service's are not. They mix every backend, do not know the route template and count the proxy's own errors. If the service does not emit the metric, that is the first gap to close: point it out and propose the instrumentation (`languages/`). What only the proxy sees (no backend available, refused connection) becomes a separate, identified alert (`alerting.md` §5.1).

## 4. Specification vs implementation

Write both:

- **Specification** (for humans): "proportion of `POST /checkout` requests in production that return without a server error in less than 800 ms".
- **Implementation** (for the machine): query over `http.server.request.duration` filtering `http.route="/checkout"`, `deployment.environment.name="production"`; valid = total minus exclusions; good = no `error.type` **and** in the `≤ 0.8` bucket. Syntax per backend in `backends/`.

Good and valid events follow the "counts toward the SLI?" table in `errors.md`: 4xx counts as good; own 429, cancellations and synthetic traffic are left out of the valid ones.

**Pitfall:** the SLI's latency threshold has to **coincide with a bucket boundary** of the histogram. With buckets `…0.75, 1…` and a 0.8 s threshold, the backend interpolates and the SLI becomes imprecise. Choose the threshold among the existing boundaries or adjust the buckets (through a View, `metrics.md`).

## 5. Choosing the target

Start from the **historical data** (2–4 weeks): what was the real SLI? The initial target sits slightly below typical performance, so it neither breaks on the first day nor is too loose. Never pick "99.99%" as a guess.

| SLO | Budget in 28 days | Budget in 30 days |
|---|---|---|
| 99% | 6h43 | 7h12 |
| 99.5% | 3h22 | 3h36 |
| 99.9% | 40 min | 43 min |
| 99.95% | 20 min | 22 min |
| 99.99% | 4 min | 4 min |

- **Serial dependencies limit the target:** if checkout depends on three services at 99.9% each, the realistic maximum is ~99.7% (0.999³).
- **Every extra nine is expensive:** redundancy, stricter on-call, slower delivery. The target should be the one users actually notice, not the highest possible.

## 6. Window

Default: **28-day rolling window** — it always contains 4 of each weekday, so peak Mondays do not distort the comparison. The alternative is the calendar month (useful for aligning with a contractual SLA), which "resets" the budget on day 1 and encourages the wrong behavior at the end of the month.

## 7. Low traffic

With 50 requests per hour, one failure becomes 2% errors. Options:

- constant **synthetic traffic** to have a statistical base (marked and excluded from the user SLI, or used in its own SLI);
- a **longer window** or an SLI aggregated over several similar journeys;
- a **count threshold** ("at most N failures per week") instead of a proportion;
- **minimum volume** in the alerts (`alerting.md`).

## 8. Error budget policy

The SLO only changes decisions if there is a written policy agreed with product:

- **Healthy budget:** normal delivery; you can take risks (larger deploys, experiments).
- **Budget running out (e.g. < 25% left):** releases with more care, prioritize reliability items.
- **Budget exhausted:** freeze non-urgent features until it recovers; focus on reliability; postmortem of the biggest consumers.
- **Who decides** exceptions (e.g. a launch with a marketing date).
- **Planned maintenance** consumes budget or not — decide and write it down.

Template in `instrumentation-plan.md`/`slo.yaml` (description field) or its own document.

## 9. SLO per journey vs per service

- **Per journey** (the default): measures what the user feels, spans services.
- **Never a single SLO for the whole service** (`SLO-06`): with 95% of the traffic in `GET /products`, a `POST /checkout` failing 100% of the time barely moves the total. Symptoms: SLI without a route/operation filter, one file named after the service.
- **Per service** (internal, between teams): the platform offers an SLO to the product teams; useful for internal contracts.
- Composing: a journey's SLO cannot be higher than the product of the SLOs of its critical serial dependencies — use that to negotiate internal targets.

**How to choose the journeys:**

1. Start from the inventory in `coverage.md`: every entry point (route + method, queue, job).
2. Group by what the user wants to do, and propose the critical ones: if it stops, does the user notice or does the company lose money? The user confirms the list (`critical-journeys.md` §1). Health checks, metrics and internal administration stay out.
3. Keep **3–5 critical journeys** per service, each with its own file and its own target. The rest stays on the dashboard, without an SLO. Say in the answer which ones were left out and why.
4. For each journey, availability + latency; for an asynchronous one, success + delay (`async-and-batch.md`).

Example for an orders service with 14 routes and 2 consumers:

| Journey | Operation (SLI filter) | SLIs |
|---|---|---|
| place an order | `POST /orders` | availability, latency ≤ 1 s |
| follow the order | `GET /orders/{id}` | availability, latency ≤ 300 ms |
| order confirmation | consumer of `orders.created` | processed without error, delay ≤ 60 s |
| — (no SLO) | catalog admin routes, `/actuator/**`, exports | dashboard only |

With Micrometer the filter is `uri="/orders",method="POST"` on `http_server_requests_seconds` (`backends/prometheus-grafana.md` §4).

Check the result with `python scripts/lint_rules.py observability/ --summary`: one row per SLO, with journey, source metric, operation and alerts.

## 10. Format and tools

`observability/slo/<journey>.yaml` in the **OpenSLO** format is the **source of truth**; alert rules and dashboards derive from it. Template: `templates/slo.yaml`.

```yaml
apiVersion: openslo/v1
kind: SLO
metadata:
  name: checkout-availability
  displayName: Checkout — availability
  annotations:
    observability/owner: team-payments
    observability/journey: checkout
    observability/runbook: observability/runbooks/checkout-availability.md
    observability/provisional: "false"
spec:
  description: POST /checkout requests without a server error
  service: checkout
  indicator:
    metadata:
      name: checkout-good-requests
    spec:
      ratioMetric:
        counter: true
        good:
          metricSource:
            type: Prometheus          # or the backend in use
            spec:
              query: <good events query — see backends/>
        total:
          metricSource:
            type: Prometheus
            spec:
              query: <valid events query — see backends/>
  timeWindow:
    - duration: 28d
      isRolling: true
  budgetingMethod: Occurrences
  objectives:
    - displayName: Availability
      target: 0.995
```

Rule generation:
- **Prometheus/Mimir:** suggest **Sloth** or **Pyrra** to generate recording rules and burn rate alerts from the SLO (see `backends/prometheus-grafana.md`).
- **Vendors** (Datadog, New Relic, Honeycomb, Grafana Cloud, Dynatrace…): use the native SLO feature, translating the `slo.yaml` fields.
- Write rules by hand only if the user does not want an extra tool.

## 11. Project without history

Do not make up a target. Create the SLO as **provisional** (`observability/provisional: "true"`), with an explained conservative target, measure for **2–4 weeks** and only then set the target. Until then, the derived alerts are **tickets**, not pages. Record the review date.

## 12. Review

Quarterly (or after big incidents). Bring: real SLI vs target, budget consumed and why, alerts fired vs real incidents, user complaints not captured by the SLI (a sign of the wrong SLI). Adjust the target, the SLI or the policy. SLO dashboard: `dashboards.md`.

## 13. Anti-patterns

Details in `anti-patterns.md`: `SLO-01` (SLO on CPU/memory), `SLO-02` (100% target), `SLO-03` (too many SLOs — ideally 3–5 per service), `SLO-04` (latency threshold off a bucket boundary), `SLO-05` (target without historical data), `SLO-06` (one SLO for the whole service), `SLO-07` (SLI measured at the proxy), `SLO-08` (journeys chosen without the user), `MET-03` (average latency SLI), `ERR-01` (4xx counted against the server's SLO).
