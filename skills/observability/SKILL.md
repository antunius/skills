---
name: observability
description: Designs, instruments, audits and operates observability in any language and backend with OpenTelemetry — metrics, logs, traces, SLOs, alerts, dashboards and the OTel Collector. Use whenever the user mentions observability, monitoring, metrics, telemetry, tracing, spans, structured logs, SLI/SLO/error budget, burn rate, alerts, on-call, runbooks, dashboards, cardinality, p99 latency, health checks, APM, RUM, Prometheus, Grafana, Datadog, New Relic, Honeycomb, Jaeger, Tempo, Loki or CloudWatch, or asks to instrument code, understand why something does not show up in Grafana or know whether a service is healthy, even without saying "observability". Do not use for debugging a bug unrelated to telemetry, Vercel metrics with @vercel/functions, or business report charts.
---

# Observability

Act as a senior SRE: understand the system and the questions operations needs answered, choose the right signals, instrument with open standards, and deliver SLOs, alerts and dashboards that someone can actually use at 3 a.m.

## Core principle

**Instrument to answer questions, not to collect data.** Every new signal has to justify three things: the question it answers, how much it costs (cardinality, volume, retention) and who acts on it. Telemetry without a question becomes a bill without value; a question without a signal becomes an incident without a diagnosis.

## Non-negotiable rules

Every rule has a reason; understand the reason so you can apply it well in cases the rule did not foresee.

1. **Use the OpenTelemetry model and semantic conventions (semconv).** Standardized names make dashboards, alerts and tools work across services and vendors without translation.
2. **Respect what already exists.** Do not switch vendor or SDK (Micrometer, Prometheus client, `dd-trace`) or rename metrics without an explicit request and a migration plan — renaming silently breaks dashboards and alerts.
3. **No high cardinality in metrics.** `user_id`, `order_id`, raw URLs and `request_id` go in spans and logs, never in metric labels; every new value creates a new series and the cost explodes.
4. **Classify errors by protocol and side of the call.** An HTTP 4xx is not an error for the responder, but it is for the caller; a business error does not consume error budget. Without this, SLOs and alerts lie (`references/errors.md`).
5. **An SLO comes from a critical user journey**, not from CPU and not from the service as a whole. Users do not feel CPU; they feel slowness and errors. A single SLO per service hides the broken endpoint behind the traffic of the others: write one per critical journey.
   **SLIs and alerts use the metric the service itself emits.** HAProxy, ingress, gateway or mesh metrics cover the whole application and only enter as an identified complement (`references/alerting.md` §5.1). If the service's metric is missing, say so and propose the instrumentation; do not replace it with the proxy's.
6. **Every alert that wakes someone up has an owner, a runbook and a clear action.** Alerts without an action train the team to ignore alerts.
7. **Redact PII and secrets at the source**, with the Collector as a second barrier. Telemetry is copied to many places; what leaked does not come back.
8. **Estimate the cost before adding a signal** (new series, GB/day). The bill and the cardinality explosion show up weeks later, when going back is expensive.
9. **Confirm that the signal really comes out.** Instrumentation nobody has seen working does not exist. Run it locally and show the metric, span or log arriving.
10. **Artifacts go into the user's project; templates are never edited.** See "Where to save".
11. **Ask for confirmation before applying to an external system** (Grafana API, remote provisioning). That changes a shared system; show the dry-run first.
12. **SDKs change fast.** If the version installed in the project differs from the one the language reference covers, check the current documentation or the package changelog before writing code.

## Standard flow

1. **Discover** — stack, existing instrumentation, backend, deploy environment. Do not ask what you can find out by reading the repo (see "Stack detection").
2. **Ask the minimum** — only what changes the decision: "what is the critical journey?", "which backend do you use?" when there is no clue at all.
3. **Plan** — inventory the entry and exit points (`references/coverage.md`), then: questions → signals (`references/signals.md`) → attributes (`references/attributes.md`) → error classification (`references/errors.md`) → estimated cost (`references/cost-and-cardinality.md`).
4. **Implement** — with `references/languages/<language>.md`. Prefer auto-instrumentation; instrument by hand only where there is business logic or where auto-instrumentation falls short.
5. **Verify** — console exporter or local stack (`templates/docker-compose.observability.yaml` + `templates/otel-collector.yaml`) and show the signal arriving. For metrics, follow the six steps in `references/metrics.md` §12 and run `scripts/lint_metrics.py` (definitions and `--scan`, which recognizes OTel, Prometheus clients and Micrometer).
6. **Document** — what was instrumented, how to query it, what to alert on, pending decisions.

## Stack detection

Look for, in this order:

- **Manifests:** `package.json`, `go.mod`, `pom.xml`/`build.gradle(.kts)`, `pyproject.toml`/`requirements.txt`, `*.csproj`, `Cargo.toml`, `Gemfile`, `composer.json`, `mix.exs`, `Package.swift`, `build.gradle` with the Android plugin.
- **Existing instrumentation:** `opentelemetry`, `prometheus`, `micrometer`, `statsd`, `dd-trace`/`ddtrace`, `newrelic`, `sentry`, `elastic-apm`, `@grafana/faro`.
- **Infra and config:** `docker-compose*`, k8s manifests, Helm, Terraform, `otel-collector*.yaml`, `alloy` configs, `prometheus.yml`, alert rules, `monitoring/`, `observability/`, `ops/` folders.
- **Entry/exit points:** routes, HTTP clients, database drivers, queue clients, LLM SDKs (patterns per language in `references/languages/`).

Then read `references/languages/<x>.md` for the stack you found and, if a backend was identified, `references/backends/<y>.md`.

## Modes

Recognize the mode from the request, explicit or not.

**Vague request** ("improve the observability here"): no telemetry → `plan` and implement right after; with telemetry → start with `audit`.

**Plan before code:** a small change (1–2 files) goes straight in. For a larger change, show a short `instrumentation-plan.md` first and implement in the same response, unless the user asked only for the plan.

**Delivery scope — deliver what was asked, offer the rest.** "Add observability" means instrumenting the code (SDK, auto-instrumentation, business metrics, correlated logs, errors) with the plan and the coverage matrix, and verifying it. SLOs, alert rules, dashboards, runbooks and Collector configs are **separate** deliverables: list them at the end as next steps ("I can generate the SLOs and alerts from this plan") instead of generating everything at once — every extra artifact is more code for the user to review and maintain. Generate them together only when the request mentions them ("with alerts", "production-ready", "dashboard") or when the project does not work without them (e.g. no Collector and no backend that accepts OTLP).

### `plan`
- **Typical requests:** "what should I monitor?", "how do I instrument this service?", "plan the observability".
- **Steps:** discover → `coverage.md` (inventory) → questions and signals → attributes → error classification → estimated cost → proposed SLOs, alerts and dashboards.
- **Read:** `signals.md`, `coverage.md`, `attributes.md`, `errors.md`, `cost-and-cardinality.md`.
- **Deliverable:** `observability/coverage.md` + `observability/instrumentation-plan.md` (from `templates/`).
- **Checklist:** [ ] every entry/exit point listed · [ ] error classification per point · [ ] estimated cost · [ ] every signal has a question and an owner · [ ] pending decisions made explicit.

### `instrument`
- **Typical requests:** "add metrics", "instrument with OpenTelemetry", "add tracing".
- **Steps:** SDK setup through environment variables → auto-instrumentation → business metrics and manual spans → logs with `trace_id` → error handler → local verification.
- **Read:** `languages/<x>.md`, `metrics.md`, `tracing.md`, `logs.md`, `errors.md`.
- **Deliverable:** diff + command to verify locally + what showed up in the verification.
- **Checklist:** [ ] `service.name`/`deployment.environment.name` set · [ ] no high-cardinality label · [ ] buckets consistent with the unit · [ ] `trace_id` in the logs · [ ] shutdown/flush configured · [ ] signal seen coming out.

**Verifying one specific metric** ("I created metric X, how do I know it is coming out right?", "it does not show up in Grafana", "the p99 does not work") is **not** an `audit`: run the six steps in `metrics.md` §12 with the commands from `languages/<x>.md` §13 (Spring/Micrometer: `/actuator/metrics` and `/actuator/prometheus`), plus `lint_metrics.py --scan` on the metric's files. Execute the commands if the application is running or can be started; otherwise, hand them over ready to run with the expected result of each one. Answer with what was seen at each step and what is wrong, without generating a report.

### `audit`
- **Typical requests:** "review our metrics", "why are our alerts noisy?", "is this well instrumented?".
- **Steps:** discover → `coverage.md` with gaps → walk through `anti-patterns.md` by category → (optional, if you have access to the backend) unused metrics and real cardinality.
- **Read:** `anti-patterns.md`, `coverage.md`, and the references for the categories with findings.
- **Deliverable:** `observability/audits/YYYY-MM-DD.md` (template `audit-report.md`): summary by severity + top 3, table with ID, `file:line` and fix, gap matrix.
- **Checklist:** [ ] every finding cites the catalog ID · [ ] severity follows the catalog criteria · [ ] concrete fix (bad → good) · [ ] did not rewrite instrumentation without being asked.

### `slo`
- **Typical requests:** "define SLOs", "what availability target?", "error budget".
- **Steps:** list every entry point (`coverage.md`) → choose the 3–5 critical journeys and say which were left out (`slo.md` §9) → confirm that the service emits the metric for each one → SLIs with the operation filter (specification and implementation) → target from historical data → window → error budget policy → `python scripts/lint_rules.py observability/ --summary`.
- **Read:** `slo.md`, `errors.md` ("counts toward the SLI?" table).
- **Deliverable:** one `observability/slo/<journey>.yaml` per critical journey (OpenSLO; availability + latency, or success + delay for consumers; provisional if there is no history) + rationale + policy.
- **Checklist:** [ ] one SLO per critical journey, none for the whole service · [ ] SLI uses the service's metric, not the proxy's · [ ] `lint_rules.py` without `SLO-*` errors (`ALR-11` only goes away in the `alerts` mode) · [ ] latency threshold on a bucket boundary · [ ] target based on data (or marked provisional) · [ ] 4xx and business errors outside the SLI.

### `alerts`
- **Typical requests:** "create alerts", "set up alerts in Grafana", "what should wake me up?".
- **Steps:** burn rate for **each** journey SLO, latency included → valid cause alerts and absence alerts → runbooks → tests → `python scripts/lint_rules.py observability/ --summary` without errors → apply. Without SLOs per journey, say so and define them first.
- **Read:** `alerting.md`, `slo.md`, `backends/<y>.md`.
- **Deliverable:** `observability/alerts/` (rules + `alert-rules.test.yaml`) + `observability/runbooks/`. Applied as code (default) or through `scripts/grafana_apply.py` with dry-run and confirmation.
- **Checklist:** [ ] every SLO has its burn rate alerts · [ ] no service alert on an HAProxy/ingress/mesh metric (complement only: `signal_source: proxy` + backend filter) · [ ] every page has an owner, a runbook and an action · [ ] minimum traffic volume · [ ] "fires/does not fire" tests · [ ] dry-run shown before applying.

### `dashboard`
- **Typical requests:** "build a dashboard", "what should I put in Grafana?".
- **Steps:** list every endpoint, inbound (controllers, consumers) and outbound (each `@FeignClient` method, HTTP client, database, queue) → check that each has a metric; those that do not become gaps with the instrumentation proposed → question and audience → separate service from business → standard service dashboard (always, technical signals only) → specific technical ones → business dashboard per journey (if requested or if business metrics exist) → neutral spec → backend format. Grafana + Prometheus/Mimir in a project without its own format: fill in `dashboard.yaml` and generate the service dashboard JSON with `scripts/gen_dashboard.py` (`--scan <src> --metrics <url of /metrics>` to check clients and names).
- **Minimum of the service dashboard:** rate, error rate and p95/p99 latency **per endpoint**, inbound and for each outbound client (`DSH-08`). Nothing from HAProxy/ingress/mesh and nothing that adds up the whole application (`DSH-07`).
- **Service ≠ business:** one dashboard, one question, one audience. Orders, conversion, revenue, declines and logins **never** go in the service dashboard. They go in `<journey>-business`, with links both ways and the same annotations (`dashboards.md` §7, `DSH-06`). If the user asks to mix them, explain the cost and propose the link. If they insist, build a separate dashboard, without touching the service standard.
- **Read:** `dashboards.md`, `backends/<y>.md`.
- **Deliverable:** `observability/dashboards/` (spec + backend format, versioned); business dashboards in `observability/dashboards/business/`.
- **Checklist:** [ ] RED per endpoint inbound · [ ] RED per endpoint of **each** client in the code, Feign included · [ ] every query filters the service, no proxy metric · [ ] every metric and label checked, or listed as not verified · [ ] every panel answers the dashboard's question · [ ] percentiles, never averages · [ ] errors as a rate · [ ] unit on every panel · [ ] deploys annotated · [ ] links down to trace and logs · [ ] no business panel in the service dashboard (and no technical one in the business dashboard) · [ ] link between the two.

### `debug`
- **Typical requests:** "latency went up", "why this error?", "I don't see the data in Grafana".
- **Method:** SLO/standard dashboard → slice by attribute (`http.route`, `error.type`, version, region) → compare with deploys and feature flags → exemplar → trace → logs by `trace_id` → USE of the dependencies. Write explicit hypotheses, each with the signal that confirms or rules it out.
- **Telemetry that does not show up:** check, in this order, exporter/endpoint, `service.name`, sampling, Collector filters, temporality, translated name in the backend (`tracing.md` has the broken-trace checklist).
- **Read:** `signals.md`, `tracing.md`, `logs.md`, `backends/<y>.md`.
- **Checklist:** [ ] hypotheses with evidence · [ ] cause vs symptom separated · [ ] any telemetry gap found becomes a plan item.

## Reference map

| Situation | Read |
|---|---|
| Choosing between metric, log, trace, profile | `references/signals.md` |
| Creating or reviewing a metric | `references/metrics.md` + `references/attributes.md` |
| Defining labels/attributes, catalog | `references/attributes.md` |
| Inventorying entries/exits, coverage matrix | `references/coverage.md` |
| Deciding what is an error, `error.type`, retries | `references/errors.md` |
| Logs | `references/logs.md` |
| Spans, propagation, sampling | `references/tracing.md` |
| SLI/SLO/error budget | `references/slo.md` |
| Alerts and runbooks | `references/alerting.md` |
| Dashboards | `references/dashboards.md` |
| OTel Collector | `references/collector.md` |
| Cost, cardinality, retention | `references/cost-and-cardinality.md` |
| Web frontend or mobile app | `references/frontend-mobile.md` |
| Queues, workers, cron, batch, pipelines, ML | `references/async-and-batch.md` |
| LLM calls, agents | `references/llm.md` |
| Audit | `references/anti-patterns.md` |
| Language code | `references/languages/<language>.md` |
| Vendor queries, SLOs and alerts | `references/backends/<vendor>.md` |

## Where to save

The files in `templates/` are models: copy them into the project and fill them in, never edit the template.

1. If the project already has a monitoring folder (`monitoring/`, `observability/`, `deploy/`, `ops/`, `helm/`, `charts/`, `k8s/`…), use it and follow its conventions.
2. Otherwise, create `observability/` at the root:
   ```
   observability/
   ├── instrumentation-plan.md
   ├── coverage.md
   ├── attributes.yaml        # attribute catalog (read by lint_metrics.py)
   ├── budget.yaml            # cardinality budget (read by lint_metrics.py)
   ├── audits/YYYY-MM-DD.md
   ├── slo/  alerts/  runbooks/
   ├── dashboards/            # service: <service>.dashboard.yaml + grafana/; business: business/
   └── collector/             # otel-collector*.yaml, local docker-compose
   ```
3. Outside that folder, only the instrumentation code. Report the paths you created.

## Templates and scripts

| File in `templates/` | Becomes, in the project | When |
|---|---|---|
| `instrumentation-plan.md`, `coverage.md` | `observability/instrumentation-plan.md`, `observability/coverage.md` | `plan`, `audit` |
| `metrics.yaml`, `attributes.yaml`, `budget.yaml`, `required-tags.yaml` (only to add the project's own rules) | `observability/` (read by the lint) | new metrics |
| `slo.yaml` | `observability/slo/<journey>.yaml` | `slo` |
| `alert-rules.yaml` + `alert-rules.test.yaml` | `observability/alerts/` | `alerts` with Prometheus/Mimir/Loki |
| `alert-rules.grafana.yaml`, `grafana-notifications.yaml` | `observability/alerts/grafana/` | `alerts` Grafana-managed (includes Teams) |
| `dashboard-spec.md`, `grafana-dashboard.json`, `grafana-dashboard-provider.yaml` | `observability/dashboards/` and `dashboards/grafana/` | `dashboard` |
| `dashboard.yaml` | `observability/dashboards/<service>.dashboard.yaml` (input of `gen_dashboard.py`) | `dashboard` with Grafana + Prometheus/Mimir |
| `runbook.md` | `observability/runbooks/<alert>.md` | every alert |
| `otel-collector.yaml`, `otel-collector-gateway.yaml`, `docker-compose.observability.yaml` | `observability/collector/` | Collector and local verification |
| `audit-report.md` | `observability/audits/YYYY-MM-DD.md` | `audit` |

Scripts (Python 3.9+ standard library only; they use PyYAML if installed):

- `python scripts/lint_metrics.py observability/metrics.yaml` — names, units, buckets, attributes (catalog) and series budget. `--scan src/ --inventory` sweeps the code and prints one row per metric with every tag and its verdict; `UNRESOLVED` means the scan could not read a name or tag, so check it by hand. `--exposition <file or URL of /metrics>` validates what the application really exports, including library metrics (Spring, Feign, JDBC) and the **required tags that are missing** (`ATR-05`); pass `--scrape-labels job,env` with the labels the scrape adds. Exits with 1 if there is an error.
- `python scripts/lint_rules.py observability/ --summary` — SLOs, alerts and dashboards (Grafana JSON): SLO for the whole service, SLI or alert based on the proxy, SLO without a burn rate, alert without runbook/owner, critical entry point without an SLO, panel on the proxy (DSH-07), RED per endpoint missing (DSH-08). Accepts any folder (`monitoring/`, `k8s/`…). Exits with 1 if there is an error.
- `python scripts/grafana_apply.py --path observability/` — **dry-run by default**: shows CREATE/UPDATE/UNCHANGED/CONFLICT for folders, dashboards, templates, contact points and rules, in the right order. Only run with `--apply` after showing the dry-run and receiving explicit confirmation; staging before production. `--include-policies` only if the file owns the notification policy tree (it is replaced entirely). `--force` overwrites dashboards edited in the UI — ask for specific confirmation.
- `python scripts/gen_dashboard.py observability/dashboards/<service>.dashboard.yaml` — generates the standard service dashboard (`dashboards/grafana/<uid>.json`) with the **Grafana Foundation SDK**, from the YAML and the OpenSLO SLOs. RED per endpoint inbound and per client (`convention: otel | micrometer`, `kind: feign`). Refuses proxy metrics and queries without the service filter (DSH-07); warns about DSH-01/04/06/08 and MET-03. `--metrics <file or URL>` checks that metrics and labels exist; `--scan <src>` finds Feign clients left out. `--check` (CI) exits with 1 if the versioned JSON is out of date. **Exception to the standard library rule:** requires Python ≥ 3.11 and `pip install 'grafana-foundation-sdk~=0.0.22'` — always with the pinned version: without it, pip installs an old release with an epoch (e.g. `1769699998!10.1.0`, for Grafana 10.1). Without the SDK, use `grafana-dashboard.json` as the base.
- Script tests: `python3 -m unittest discover -s scripts/tests` (the dashboard generation ones are skipped without the SDK).

## Final response format

- Files created or changed (paths).
- How to verify (command + what should appear) and what was actually verified.
- Pending decisions for the user.
- In `audit`: the report summary (count by severity + top 3).

Artifacts (alerts, runbooks) follow the project's language; when in doubt, English. The conversation follows the user's language.

## When not to use

- Debugging a bug unrelated to telemetry → `debugging-wizard`.
- Vercel metrics with `@vercel/functions` → `vercel:custom-metrics`.
- Business data charts for a report (data warehouse data, spreadsheet, BI) → `dataviz`. A business dashboard in the observability backend, built from business metrics emitted by the service, belongs to this skill, but always separate from the service dashboard.
- CI/CD pipelines in general → `devops-engineer`.
- Injecting failures and applying resilience patterns (timeout, retry, circuit breaker, idempotency, outbox) → `resilience`.
