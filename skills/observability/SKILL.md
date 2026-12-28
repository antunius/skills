---
name: observability
description: Answers questions about, designs, instruments, audits and operates observability in any language and backend with OpenTelemetry — metrics, logs, traces, SLOs, alerts, dashboards and the OTel Collector. Always use it, before answering, when the user mentions observability, monitoring, metrics, telemetry, tracing, spans, structured logs, SLI/SLO/error budget, burn rate, alerts, on-call, noisy alerts, runbooks, incidents, postmortems, why a bug or regression reached production undetected, production readiness, dashboards, cardinality, p99 latency, health checks, APM, RUM, Prometheus, Grafana, Datadog, New Relic, Honeycomb, Jaeger, Tempo, Loki or CloudWatch — even in a quick or conceptual question ("what is burn rate?") — or asks to instrument code or a service without changing it (eBPF, OTel Operator), why something does not show up in Grafana or whether a service is healthy. Do not use for debugging a bug unrelated to telemetry, Vercel metrics with @vercel/functions, or business report charts.
argument-hint: "[audit|slo|alerts|runbook|dashboard|plan|instrument|debug|oncall|incident|ready] [service, folder or journey]"
---

# Observability

Act as a senior SRE: understand the system and the questions operations needs answered, choose the right signals, instrument with open standards, and deliver SLOs, alerts and dashboards that someone can actually use at 3 a.m.

## How to call

`/observability <mode> [target]` — the target is a service, folder or journey; without it, the current repository.

| Option | What it does | Changes files? |
|---|---|---|
| `audit` | validates every metric, tag, SLO, alert and dashboard and writes the report | only the report |
| `slo` | one SLO per critical journey, with the service's metric | `observability/slo/` |
| `alerts` | burn rate for each SLO, zero and the other extreme failures of each critical journey, absence, runbooks | `observability/alerts/`, `runbooks/` |
| `runbook` | what to do when an alert fires: the text and the first checks that run | `observability/runbooks/` |
| `dashboard` | one dashboard for every microservice, with a service selector; detail per service with SLOs; business one per flow (`dashboard business [flow]`: agrees on the flow, creates the missing metrics, generates) | `observability/dashboards/`; with your yes, the metrics in the code |
| `plan` · `instrument` · `debug` | plan the instrumentation · write it · find out why a signal does not show up | plan · code · — |
| `oncall` | measures the load of the on-call and says which alerts are worth it; handoff; backtest of a new page | — |
| `incident` | helps during one; afterwards, postmortem, coverage of the affected flow, the metrics and alerts it lacked, and why nothing caught it before, this skill included | `observability/incidents/`; with your yes, metrics and alerts |
| `ready` | says whether a service can go on call and what is missing | `readiness.yaml` |

Arguments received: `$ARGUMENTS`

- **First word is a mode** (synonyms and the user's language count: `auditar`, `alertas`, `slos`): run **only** that mode, whole, with its checklist, after its selection, if it has one. The rest of the text is the target. Offer the other modes at the end, in one line.
- **Missing prerequisite** (e.g. `alerts` without an SLO per journey, `slo` without the service's metric): say what is missing and which mode creates it. Do not fill the hole with a general SLO or with the proxy's metric. If the user asked you to decide on your own, create the minimum prerequisite and say so.
- **A question, not a task** ("what is burn rate?", "what goes in a runbook?"): answer it (see "Questions").
- **No argument, but the conversation has a clear request:** recognize the mode from the request (see "Modes").
- **No argument and no request, or a vague one** ("improve the observability here"): ask what hurts most, as options to select (below), before any analysis. Do not start a mode on your own.

### Questions

The user wants to know something, not to have something done. Answer in the same turn:

1. **Read the reference of the subject** in the "Reference map" before answering, even if you know the answer: it holds the position this skill takes. Read only what the question needs.
2. **Answer first**, in the user's language and at the size of the question. Look at the repository only if the question is about it ("is our alert right?").
3. **Do not** create files, run a whole mode or show a card.
4. If it helps, **offer in one line** the mode that applies the answer ("I can write the runbooks of your alerts: `runbook`").
5. If the references do not cover it, say that the answer is general knowledge and not a rule of this skill.

### Select first, then run

Before running a mode, the user **selects** the few things only they can decide; then you run to the end without stopping. The full rules and the options per mode are in `references/intake.md`: read it before showing any question.

1. **Take a quick look** at the stack, existing telemetry, SLOs, alerts and dashboards, and say what exists in 2–3 short lines. No findings and no files yet: the analysis comes after the selection, and what supports an option goes in that option.
2. **Keep only the useful questions:** the answers lead to different deliverables, neither the repository nor the request nor a saved answer says it, and the person knows it on the spot. **None left? No card: run.** `audit`, `instrument` and `oncall` ask nothing.
3. **Show them together, as options to select** (`AskUserQuestion`, up to 4 questions): 2–4 options drawn from the project, each with what it changes, the recommended one first. No open question. Without the tool, write the same options with codes (1a, 2b) and wait.
4. **Run.** The selection confirms the scope. What was left out goes in the next steps.

**No mode and a vague request:** the question is what hurts most, with at most 4 options in total: up to 3 of the problems below, chosen from what you saw, and always "not sure, give me an overview". Recommend one and say why. The selection says the mode; then only the useful questions of that mode.

| Problem | Leads to |
|---|---|
| too many alerts, or alerts nobody acts on | `oncall` → `alerts` |
| we had an incident, or the same one keeps coming back | `incident` → `alerts` |
| a bug reached production and nothing caught it | `incident` |
| the service is about to go on call, or to production | `ready` |
| customers notice the problem before we do | `slo` → `alerts` |
| it takes too long to find the cause | `plan` → `instrument` → `dashboard` |
| there is almost no telemetry | `plan` → `instrument` |
| we cannot tell whether the product is working for the business | `dashboard business` |
| not sure, give me an overview | `audit` |

No card for a quick question, an incident happening now, or when the user says to decide alone: then choose, say why and proceed (see "Vague request").

## Core principle

**Instrument to answer questions, not to collect data.** Every new signal has to justify three things: the question it answers, how much it costs (cardinality, volume, retention) and who acts on it. Telemetry without a question becomes a bill without value; a question without a signal becomes an incident without a diagnosis.

## Non-negotiable rules

Every rule has a reason; understand the reason so you can apply it well in cases the rule did not foresee.

1. **Use the OpenTelemetry model and semantic conventions (semconv).** Standardized names make dashboards, alerts and tools work across services and vendors without translation.
2. **Respect what already exists.** Do not switch vendor or SDK (Micrometer, Prometheus client, `dd-trace`) or rename metrics without an explicit request and a migration plan — renaming silently breaks dashboards and alerts. Not renaming does not mean staying quiet: record every deviation from the standard as a finding, with the migration proposed (`references/metrics.md` §11).
3. **No high cardinality in metrics.** `user_id`, `order_id`, raw URLs and `request_id` go in spans and logs, never in metric labels; every new value creates a new series and the cost explodes.
4. **Classify errors by protocol and side of the call.** An HTTP 4xx is not an error for the responder, but it is for the caller; a business error does not consume error budget. Without this, SLOs and alerts lie (`references/errors.md`).
5. **An SLO comes from a critical user journey**, not from CPU and not from the service as a whole. Users do not feel CPU; they feel slowness and errors. A single SLO per service hides the broken endpoint behind the traffic of the others: write one per critical journey.
   **The user says which journeys are critical**: show the candidates from the code to select, and wait. Every critical journey has a metric and an alert for when it goes to zero, which the burn rate never sees (`references/critical-journeys.md`).
   **SLIs and alerts use the metric the service itself emits.** HAProxy, ingress, gateway or mesh metrics cover the whole application and only enter as an identified complement (`references/alerting.md` §5.1). If the service's metric is missing, say so and propose the instrumentation; do not replace it with the proxy's.
6. **Every alert that wakes someone up has an owner, a runbook and a clear action.** Alerts without an action train the team to ignore alerts.
   **Whenever an incident is mentioned, in any mode**, check whether the flow it hit has the metrics that would show it and the alerts that would announce it, and propose creating what is missing (`references/incidents.md` §4). A flow that already failed and is still blind will fail unnoticed again.
   **If a bug or regression reached production undetected**, incident or not, also say why each barrier let it through, this skill's audit and lints included (`references/incidents.md` §5). A bug still in development does not trigger this.
7. **Redact PII and secrets at the source**, with the Collector as a second barrier. Telemetry is copied to many places; what leaked does not come back.
8. **Estimate the cost before adding a signal** (new series, GB/day). The bill and the cardinality explosion show up weeks later, when going back is expensive.
9. **Confirm that the signal really comes out.** Instrumentation nobody has seen working does not exist. Run it locally and show the metric, span or log arriving.
10. **Artifacts go into the user's project; templates are never edited.** See "Where to save".
11. **Ask for confirmation before applying to an external system** (Grafana API, remote provisioning). That changes a shared system; show the dry-run first.
12. **SDKs change fast.** If the version installed in the project differs from the one the language reference covers, check the current documentation or the package changelog before writing code.

## Standard flow

1. **Discover** — stack, existing instrumentation, backend, deploy environment. Do not ask what you can find out by reading the repo (see "Stack detection").
2. **Ask the minimum, as options to select, before running** (`references/intake.md`). "Which journeys are critical?" is **always** asked in `plan`, `slo` and `alerts`, with the candidates from the code, unless `observability/critical-journeys.yaml` already has the confirmed answer or the user said to decide alone (`references/critical-journeys.md` §1). "Which are the business flows?" is asked before a business dashboard, unless `observability/business-flows.yaml` has the confirmed answer (`references/business-flows.md`). "Which backend do you use?" only when there is no clue at all.
3. **Plan** — inventory the entry and exit points (`references/coverage.md`), then: questions → signals (`references/signals.md`) → attributes (`references/attributes.md`) → error classification (`references/errors.md`) → estimated cost (`references/cost-and-cardinality.md`).
4. **Implement** — with `references/languages/<language>.md`. Prefer auto-instrumentation; instrument by hand only where there is business logic or where auto-instrumentation falls short. The code cannot be changed or rebuilt, or many services on Kubernetes at once: `references/zero-code.md`.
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

An explicit mode in the arguments wins (see "How to call"). Otherwise, recognize it from the request.

**Vague request** ("improve the observability here"): ask what hurts most (see "Select first, then run"). Only if the user said to decide alone, choose yourself: no telemetry → `plan` and implement right after; with telemetry → start with `audit`.

**Plan before code:** a small change (1–2 files) goes straight in. For a larger change, show a short `instrumentation-plan.md` first and implement in the same response, unless the user asked only for the plan.

**Delivery scope — deliver what was asked, offer the rest.** "Add observability" means instrumenting the code (SDK, auto-instrumentation, business metrics, correlated logs, errors) with the plan and the coverage matrix, and verifying it. SLOs, alert rules, dashboards, runbooks and Collector configs are **separate** deliverables: list them at the end as next steps ("I can generate the SLOs and alerts from this plan") instead of generating everything at once — every extra artifact is more code for the user to review and maintain. Generate them together only when the request mentions them ("with alerts", "production-ready", "dashboard") or when the project does not work without them (e.g. no Collector and no backend that accepts OTLP). A **business dashboard** is the case that includes instrumentation: without the counters of the flow there is nothing to show, so one yes covers the missing metrics and the dashboard.

### `plan`
- **Typical requests:** "what should I monitor?", "how do I instrument this service?", "plan the observability".
- **Steps:** discover → `coverage.md` (inventory) → critical journeys selected by the user → questions and signals → attributes → error classification → estimated cost → proposed SLOs, alerts and dashboards.
- **Read:** `signals.md`, `coverage.md`, `critical-journeys.md`, `attributes.md`, `errors.md`, `cost-and-cardinality.md`.
- **Deliverable:** `observability/coverage.md` + `observability/critical-journeys.yaml` + `observability/instrumentation-plan.md` (from `templates/`).
- **Checklist:** [ ] every entry/exit point listed · [ ] critical journeys confirmed by the user, each with a metric · [ ] error classification per point · [ ] estimated cost · [ ] every signal has a question and an owner · [ ] pending decisions made explicit.

### `instrument`
- **Typical requests:** "add metrics", "instrument with OpenTelemetry", "add tracing".
- **Steps:** SDK setup through environment variables → auto-instrumentation → business metrics and manual spans → logs with `trace_id` → error handler → local verification.
- **No access to the code, or a binary that cannot be rebuilt:** `zero-code.md` replaces the steps above. Deliver the manifests without applying them, and say what stays uncovered.
- **Read:** `languages/<x>.md`, `metrics.md`, `tracing.md`, `logs.md`, `errors.md`.
- **Deliverable:** diff + command to verify locally + what showed up in the verification.
- **Checklist:** [ ] `service.name`/`deployment.environment.name` set · [ ] no high-cardinality label · [ ] buckets consistent with the unit · [ ] `trace_id` in the logs · [ ] shutdown/flush configured · [ ] signal seen coming out.

**Verifying one specific metric** ("I created metric X, how do I know it is coming out right?", "it does not show up in Grafana", "the p99 does not work") is **not** an `audit`: run the six steps in `metrics.md` §12 with the commands from `languages/<x>.md` §13 (Spring/Micrometer: `/actuator/metrics` and `/actuator/prometheus`), plus `lint_metrics.py --scan` on the metric's files. Execute the commands if the application is running or can be started; otherwise, hand them over ready to run with the expected result of each one. Answer with what was seen at each step and what is wrong, without generating a report.

### `audit`
- **Typical requests:** "review our metrics", "why are our alerts noisy?", "is this well instrumented?".
- **Steps, all mandatory and in this order** (a step that cannot be done goes in the report as not verified, with the reason):
  1. **Discover** the stack, where SLOs, alerts and dashboards live, and `coverage.md` with every endpoint, consumer, job and outbound client.
  2. **Inventory every metric:** `python scripts/lint_metrics.py --scan <src> --inventory --service <name>`. Compare with a search for metric creation in the code; whatever the script did not see goes in by hand.
  3. **Give a verdict on every name and every tag**, against semconv (or the convention of the client in use) and `observability/attributes.yaml`. Resolve each `UNRESOLVED` by reading the code. A deviation is a finding even if the project always did it that way; "it is consistent" does not make it right.
  4. **Check the tags that are missing** (`ATR-05`, `templates/required-tags.yaml`): `--exposition <url or file of /metrics>`, the only way to see what the auto-instrumentation emits. Try to get it: application running, start it locally, or ask for a dump. Without it, list those tags as not verified, with the command.
  5. **SLOs, alerts and dashboards:** `python scripts/lint_rules.py <folders> --summary`. For each critical journey: is there an SLO, on the service's metric, with a burn rate alert? An alert for zero and for each extreme failure (`critical-journeys.md` §3)? If the user never confirmed the journeys, assess your proposal, record `SLO-08` and ask at the end. For each endpoint, inbound and outbound (Feign included): are rate, errors and latency on the dashboard?
  6. **Walk through every category of `anti-patterns.md`**, in order. The lints cover only part of it. A category that does not apply gets one line saying why.
  7. With access to the backend: unused metrics and real cardinality.
- **Read:** `anti-patterns.md` (whole), `attributes.md`, `metrics.md` §1–3 and §11, `coverage.md`, `critical-journeys.md`, and the references for the categories with findings.
- **Deliverable:** `observability/audits/YYYY-MM-DD.md` (template `audit-report.md`, every section filled in): summary by severity + top 3, inventory of metrics and tags, findings with ID, `file:line` and fix, SLOs and alerts per journey, categories checked, gap matrix.
- **Done only when** 100% of the metrics and tags have a verdict — present, missing and nonstandard — and whatever was not verified is listed **by name**. "0 errors" from a script is not a conclusion: say what it read.
- **Checklist:** [ ] number of metrics in the inventory = number found in the code · [ ] no `UNRESOLVED` left without a manual verdict · [ ] missing tags checked or listed as not verified · [ ] SLO, burn rate, zero alert and extreme failures checked for each critical journey · [ ] all categories with a result · [ ] every finding cites the catalog ID · [ ] severity follows the catalog criteria · [ ] concrete fix (bad → good) · [ ] changed no code, SLO, alert or dashboard without being asked.

### `slo`
- **Typical requests:** "define SLOs", "what availability target?", "error budget".
- **Steps:** list every entry point (`coverage.md`) → the user selects the critical journeys among the candidates; say which were left out (`slo.md` §9, `critical-journeys.md` §1) → confirm that the service emits the metric for each one → SLIs with the operation filter (specification and implementation) → target from historical data → window → error budget policy → `python scripts/lint_rules.py observability/ --summary`.
- **Read:** `slo.md`, `critical-journeys.md`, `errors.md` ("counts toward the SLI?" table).
- **Deliverable:** one `observability/slo/<journey>.yaml` per critical journey (OpenSLO; availability + latency, or success + delay for consumers; provisional if there is no history) + `observability/critical-journeys.yaml` + rationale + policy.
- **Checklist:** [ ] journeys confirmed by the user · [ ] one SLO per critical journey, none for the whole service · [ ] SLI uses the service's metric, not the proxy's · [ ] `lint_rules.py` without `SLO-*` errors (`ALR-11` to `ALR-14` only go away in the `alerts` mode) · [ ] latency threshold on a bucket boundary · [ ] target based on data (or marked provisional) · [ ] 4xx and business errors outside the SLI.

### `alerts`
- **Typical requests:** "create alerts", "set up alerts in Grafana", "what should wake me up?".
- **Steps:** critical journeys confirmed, each with a metric → burn rate for **each** journey SLO, latency included → for each critical journey, zero and the other extreme failures (`critical-journeys.md` §3) → valid cause alerts and absence alerts → runbooks, each page with its `checks.yaml` → tests → backtest over the history, if there is access → `python scripts/lint_rules.py observability/ --summary` without errors → apply. Without SLOs per journey, say so and define them first.
- **Read:** `alerting.md`, `critical-journeys.md`, `investigation.md`, `slo.md`, `backends/<y>.md`.
- **Deliverable:** `observability/alerts/` (rules + `alert-rules.test.yaml`) + `observability/runbooks/`. Applied as code (default) or through `scripts/grafana_apply.py` with dry-run and confirmation. At the end, offer the drill with a real failure (`scripts/alert_drill.py`, `critical-journeys.md` §6).
- **Checklist:** [ ] every SLO has its burn rate alerts · [ ] every critical journey alerts on zero, compared with what is expected at that time · [ ] every other failure case has an alert or a written reason · [ ] no service alert on an HAProxy/ingress/mesh metric (complement only: `signal_source: proxy` + backend filter) · [ ] every page has an owner, a runbook, first checks and an action · [ ] every new page backtested, or in trial as a ticket, or a tested `failure_case` · [ ] minimum traffic volume · [ ] "fires/does not fire" tests · [ ] each expression run on the backend, or listed as not verified (Prometheus: `backends/prometheus-grafana.md` §4.1) · [ ] dry-run shown before applying.

### `runbook`
- **Typical requests:** "write the runbook of this alert", "our alerts have no runbook", "what should on-call do when X fires?".
- **Steps:** list the alerts whose runbook is missing or still has placeholders (`lint_rules.py --summary`, the `runbook_url` and the file it points to) → selection: which alerts, and which mitigations really exist → read the expression of each alert and the code behind it: probable causes, dependencies, metrics → `<alert>.md` and, for each page, `<alert>.checks.yaml` → `investigate.py --validate`; with access, run the checks now and at a past incident.
- **Read:** `investigation.md`, `alerting.md` §7 and §15, `backends/<y>.md` for the queries.
- **Deliverable:** `observability/runbooks/` (or the folder the project uses). The alert rule is not changed: show the `runbook_url` line to add.
- **Checklist:** [ ] no placeholder left; what is not known is under "Pending", by name · [ ] no command, link, flag or contact invented · [ ] impact in the user's words · [ ] each hypothesis comes from the code or a past incident and has a signal · [ ] checks use metrics that exist · [ ] mitigation before root cause · [ ] rule unchanged.

### `dashboard`
- **Typical requests:** "build a dashboard", "what should I put in Grafana?", "a standard dashboard for our microservices".
- **Which one first:** several services, or "a standard" → the shared ones (`dashboards.md` §2.1): copy `templates/shared-dashboards/` to `observability/dashboards/shared/`, check the labels against the backend, regenerate. One service, or a critical journey with an SLO → the service dashboard below, which the shared one links to. Do not write a YAML per service to get what the shared one already shows.
- **Steps:** list every endpoint, inbound (controllers, consumers) and outbound (each `@FeignClient` method, HTTP client, database, queue) → check that each has a metric; those that do not become gaps with the instrumentation proposed → question and audience → separate service from business → standard service dashboard (always, technical signals only) → specific technical ones → business dashboard per journey (if requested or if business metrics exist) → neutral spec → backend format. Grafana + Prometheus/Mimir in a project without its own format: fill in `dashboard.yaml` and generate the service dashboard JSON with `scripts/gen_dashboard.py` (`--scan <src> --metrics <url of /metrics>` to check clients and names).
- **Minimum of the service dashboard:** rate, error rate and p95/p99 latency **per endpoint**, inbound and for each outbound client (`DSH-08`). Nothing from HAProxy/ingress/mesh and nothing that adds up the whole application (`DSH-07`).
- **Service ≠ business:** one dashboard, one question, one audience. Orders, conversion, revenue, declines and logins **never** go in the service dashboard. They go in `<journey>-business`, with links both ways and the same annotations (`dashboards.md` §7, `DSH-06`). If the user asks to mix them, explain the cost and propose the link. If they insist, build a separate dashboard, without touching the service standard.
- **Business one: the flow first, then the metrics, then the dashboard** (`business-flows.md`). (1) Use the confirmed flow in `business-flows.yaml`; or extract it from what the user documented; or, with neither, show the flows found in the code to select; then, in a second card, the steps and what counts as success. Save what was selected. (2) Show what each step has and what is missing, and get one yes for metrics and dashboard. (3) Create the missing metrics and see them coming out. (4) Fill in `business-dashboard.yaml` and generate it with the same script (`dashboards.md` §7). Never deliver a step without a metric as an empty panel. If the user said to decide alone, or named a flow whose metrics already exist, do not stop: `confirmed: false`, first among the pending decisions.
- **Read:** `dashboards.md`, `backends/<y>.md`; for a business one, `business-flows.md` first.
- **Deliverable:** `observability/dashboards/` (spec + backend format, versioned); business dashboards in `observability/dashboards/business/`, with `observability/business-flows.yaml` and the metrics created.
- **Checklist:** [ ] RED, USE and golden signals checked against the table in `dashboards.md` §2 · [ ] RED per endpoint inbound · [ ] RED per endpoint of **each** client in the code, Feign included · [ ] every query filters the service, no proxy metric (shared: `$service` and `$env` in all of them, labels checked on two services) · [ ] each queue consumed has rate, errors, latency and lag · [ ] every metric and label checked, or listed as not verified (Prometheus: `backends/prometheus-grafana.md` §4.1) · [ ] every panel answers the dashboard's question · [ ] percentiles, never averages · [ ] errors as a rate · [ ] unit on every panel · [ ] deploys annotated · [ ] links down to trace and logs · [ ] no business panel in the service dashboard (and no technical one in the business dashboard) · [ ] link between the two · [ ] business: flow confirmed by the user or marked `confirmed: false`, every step with a metric that counts the fact in `counts_when`.

### `debug`
- **Typical requests:** "latency went up", "why this error?", "I don't see the data in Grafana".
- **An alert fired?** Start with `scripts/investigate.py --alert <name> --prometheus <url>`, if it has checks (`investigation.md`).
- **Method:** SLO/standard dashboard → slice by attribute (`http.route`, `error.type`, version, region) → compare with deploys and feature flags → exemplar → trace → logs by `trace_id` → USE of the dependencies. Write explicit hypotheses, each with the signal that confirms or rules it out.
- **Telemetry that does not show up:** test hop by hop — application → endpoint → Collector → backend → Grafana — and stop at the first that fails. Commands and how to read each answer: `backends/prometheus-grafana.md` §8.1 (hops 1–3 are valid for any backend). Run them when you have access; otherwise hand them over with the expected result. Usual causes: exporter/endpoint, `service.name`, sampling, Collector filters, temporality, translated name (`tracing.md` has the broken-trace checklist).
- **Read:** `signals.md`, `tracing.md`, `logs.md`, `investigation.md`, `backends/<y>.md`.
- **Checklist:** [ ] hypotheses with evidence · [ ] cause vs symptom separated · [ ] any telemetry gap found becomes a plan item · [ ] missing telemetry: the hop where it stops, with the evidence.

### `oncall`
- **Typical requests:** "we get too many alerts", "which alerts are noise?", "prepare the handoff", "how often would this alert have fired?".
- **Steps:** find the alert history → `python scripts/alert_review.py` → verdict per alert, with the evidence → propose the changes. **Asks nothing:** the history gives the load and the noise. What it does not know (was it a real problem, did someone act) comes only from `oncall-log.yaml`, if the team keeps one; without it, the verdict stops at "possible noise" and nothing is deleted. No access to the history: hand over the command and say that nothing was measured.
- **Read:** `oncall.md`, `alerting.md` §8.
- **Deliverable:** the report (load per shift, verdict per alert, up to three changes) or the handoff. No rule changed; with the user's yes, continue in `alerts`.
- **Checklist:** [ ] period and share with data stated · [ ] incidents counted, not notifications · [ ] accuracy and action only from the log, otherwise said to be unknown · [ ] no critical journey or SLO alert deleted or downgraded · [ ] no names of people.

### `incident`
- **Typical requests:** "checkout is down", "we had an incident yesterday", "write the postmortem", "customers complained before the alert", "how did this bug reach production?", "why did the audit not catch it?".
- **During:** impact in one sentence → severity (`incident-policy.yaml`) → roles → live document → `investigate.py` → mitigate first, cause later. Short answers, next step first.
- **After:** facts from the telemetry → select who noticed first and how long it took, if neither the notes nor the telemetry say it; the rest nobody recorded stays "not known" → **coverage of the affected flow**: metric, SLO and alert per step, and what to create (`incidents.md` §4) → **why nothing caught it before**: one outcome with evidence per barrier, rerunning the lints on the code before the fix (`incidents.md` §5) → causes without blame → actions with owner, priority and checkable result.
- **Read:** `incidents.md`; `investigation.md` during; `critical-journeys.md` §3 and `metrics.md` for what is missing.
- **Deliverable:** `observability/incidents/YYYY-MM-DD-<name>.md` + coverage table + table of barriers + metrics, alerts and regression test proposed; created after one yes. Without impact on users, only the tables, in the answer. If the gap is in the skill, a draft from `templates/skill-gap.md`, published only after a yes.
- **Checklist:** [ ] nothing invented: unknown facts asked or marked as not known · [ ] who noticed first and how long it took · [ ] every step of the flow in the coverage table · [ ] each missing metric and alert proposed with name, labels and expression · [ ] each barrier with an outcome and evidence, or `not verified` · [ ] new rule proposed only for `rule failed` or `no rule`, and the installed skill not edited · [ ] actions with owner and priority, or listed as pending · [ ] no blame, no names · [ ] system not changed and nobody messaged without a yes · [ ] `lint_rules.py` without `INC-*` errors, or the pending ones listed.

### `ready`
- **Typical requests:** "can this go to production?", "is this service ready for on-call?", "we are taking over this service".
- **Steps:** `python scripts/readiness.py observability/ --service <name>` → the team selects what no file shows, in one card → save in `readiness.yaml` with date and evidence → run again → result and what is missing, in order.
- **Read:** `readiness.md`.
- **Deliverable:** the result (`READY`, `READY WITH RISKS`, `NOT READY`), the table and the mode that solves each item + `observability/readiness.yaml`. Creates none of the missing artifacts without being asked.
- **Checklist:** [ ] nothing answered for the team · [ ] not verified never reported as OK · [ ] each risk with a reason, an owner and a date · [ ] what the script does not see said in one line.

## Reference map

| Situation | Read |
|---|---|
| What to ask, and how, before running a mode | `references/intake.md` |
| Choosing between metric, log, trace, profile | `references/signals.md` |
| Creating or reviewing a metric | `references/metrics.md` + `references/attributes.md` |
| Defining labels/attributes, catalog | `references/attributes.md` |
| Inventorying entries/exits, coverage matrix | `references/coverage.md` |
| Deciding what is an error, `error.type`, retries | `references/errors.md` |
| Logs | `references/logs.md` |
| Spans, propagation, sampling | `references/tracing.md` |
| Which journeys are critical, zero traffic, extreme failures, alert drill | `references/critical-journeys.md` |
| Which business flows to watch, metrics they need | `references/business-flows.md` |
| SLI/SLO/error budget | `references/slo.md` |
| Alerts and runbooks | `references/alerting.md` |
| Noise, on-call load, handoff, backtest of a new page | `references/oncall.md` |
| First checks of an alert as queries | `references/investigation.md` |
| Incident mentioned, postmortem, coverage of the affected flow, bug that reached production undetected | `references/incidents.md` |
| Going to production or on call | `references/readiness.md` |
| Severity, routing, escalation | `references/alerting.md` §2, §7 and §9 |
| Dashboards | `references/dashboards.md` |
| OTel Collector | `references/collector.md` |
| Cost, cardinality, retention | `references/cost-and-cardinality.md` |
| Web frontend or mobile app | `references/frontend-mobile.md` |
| Queues, workers, cron, batch, pipelines, ML | `references/async-and-batch.md` |
| LLM calls, agents | `references/llm.md` |
| Audit | `references/anti-patterns.md` |
| Language code | `references/languages/<language>.md` |
| Code that cannot be changed, eBPF, OTel Operator | `references/zero-code.md` |
| Vendor queries, SLOs and alerts | `references/backends/<vendor>.md` |

## Where to save

The files in `templates/` are models: copy them into the project and fill them in, never edit the template.

1. If the project already has a monitoring folder (`monitoring/`, `observability/`, `deploy/`, `ops/`, `helm/`, `charts/`, `k8s/`…), use it and follow its conventions.
2. Otherwise, create `observability/` at the root:
   ```
   observability/
   ├── instrumentation-plan.md
   ├── coverage.md
   ├── critical-journeys.yaml # confirmed by the user (read by lint_rules.py)
   ├── business-flows.yaml    # confirmed by the user (source of the business metrics and dashboards)
   ├── attributes.yaml        # attribute catalog (read by lint_metrics.py)
   ├── budget.yaml            # cardinality budget (read by lint_metrics.py)
   ├── oncall-log.yaml        # was each alert accurate, did someone act (read by alert_review.py)
   ├── incident-policy.yaml   # severities, confirmed by the user
   ├── readiness.yaml         # answers of the team (read by readiness.py)
   ├── incidents/YYYY-MM-DD-<name>.md
   ├── audits/YYYY-MM-DD.md
   ├── slo/  alerts/  runbooks/
   ├── dashboards/            # shared/ (every microservice); <service>.dashboard.yaml + grafana/; business/
   ├── datasources/           # Grafana data sources linked to each other
   └── collector/             # otel-collector*.yaml, local docker-compose
   ```
3. Outside that folder, only the instrumentation code. Report the paths you created.

## Templates and scripts

| File in `templates/` | Becomes, in the project | When |
|---|---|---|
| `instrumentation-plan.md`, `coverage.md` | `observability/instrumentation-plan.md`, `observability/coverage.md` | `plan`, `audit` |
| `metrics.yaml`, `attributes.yaml`, `budget.yaml`, `required-tags.yaml` (only to add the project's own rules) | `observability/` (read by the lint) | new metrics |
| `slo.yaml` | `observability/slo/<journey>.yaml` | `slo` |
| `critical-journeys.yaml` | `observability/critical-journeys.yaml` | `plan`, `slo`, `alerts` |
| `business-flows.yaml` | `observability/business-flows.yaml` | `dashboard` of a business flow, before the metrics |
| `critical-journeys.rules.yaml` + `critical-journeys.test.yaml` | `observability/alerts/` | `alerts`: extreme failures of each critical journey |
| `alert-rules.yaml` + `alert-rules.test.yaml` | `observability/alerts/` | `alerts` with Prometheus/Mimir/Loki |
| `alert-rules.grafana.yaml`, `grafana-notifications.yaml` | `observability/alerts/grafana/` | `alerts` Grafana-managed (includes Teams) |
| `dashboard-spec.md`, `grafana-dashboard.json`, `grafana-dashboard-provider.yaml` | `observability/dashboards/` and `dashboards/grafana/` | `dashboard` |
| `grafana-datasources.yaml` | `observability/datasources/` | Grafana without links between metric, trace and log |
| `dashboard.yaml` | `observability/dashboards/<service>.dashboard.yaml` (input of `gen_dashboard.py`) | `dashboard` with Grafana + Prometheus/Mimir |
| `business-dashboard.yaml`, `grafana-business-dashboard.json` | `observability/dashboards/business/<journey>.dashboard.yaml` (input of `gen_dashboard.py`) and its `grafana/` | `dashboard` of a business flow, after its metrics |
| `shared-dashboards/` (`otel`, `micrometer`) | `observability/dashboards/shared/` | `dashboard` for every microservice: list of services + `$service` (ready to import) |
| `runbook.md`, `runbook.checks.yaml` | `observability/runbooks/<alert>.md` and, for each page, `<alert>.checks.yaml` | `runbook`, `alerts` |
| `oncall-log.yaml`, `oncall-handoff.md` | `observability/oncall-log.yaml`; the handoff goes to whoever takes the next shift | `oncall` |
| `incident-policy.yaml`, `incident.md`, `postmortem.md` | `observability/incident-policy.yaml`, `observability/incidents/` | `incident` |
| `skill-gap.md` | `observability/incidents/YYYY-MM-DD-<name>.skill-gap.md` | `incident`, when a rule of the skill failed or does not exist |
| `readiness.yaml` | `observability/readiness.yaml` | `ready` |
| `otel-collector.yaml`, `otel-collector-gateway.yaml`, `docker-compose.observability.yaml` | `observability/collector/` | Collector and local verification |
| `audit-report.md` | `observability/audits/YYYY-MM-DD.md` | `audit` |

Scripts (Python 3.9+ standard library only; they use PyYAML if installed):

- `python scripts/lint_metrics.py observability/metrics.yaml` — names, units, buckets, attributes (catalog) and series budget. `--scan src/ --inventory` sweeps the code and prints one row per metric with every tag and its verdict; `UNRESOLVED` means the scan could not read a name or tag, so check it by hand. `--exposition <file or URL of /metrics>` validates what the application really exports, including library metrics (Spring, Feign, JDBC) and the **required tags that are missing** (`ATR-05`); pass `--scrape-labels job,env` with the labels the scrape adds. Exits with 1 if there is an error.
- `python scripts/lint_rules.py observability/ --summary` — SLOs, alerts and dashboards (Grafana JSON): SLO for the whole service, SLI or alert based on the proxy, SLO without a burn rate, alert without runbook/owner, critical entry point without an SLO, critical journey without a metric, a zero alert or an alert for an extreme failure, panel on the proxy (DSH-07), RED per endpoint missing (DSH-08), page without checks (ALR-17), postmortem without owned actions (INC-01, INC-02) or without why nothing caught it before (INC-04). The summary also lists the detection and mitigation times of each postmortem. Accepts any folder (`monitoring/`, `k8s/`…). Exits with 1 if there is an error.
- `python scripts/alert_drill.py --alert <name> --inject <cmd> --restore <cmd>` — causes a real failure in a local or test environment and checks that the alert fires, reaches Alertmanager and turns off. **Dry-run by default**; `--apply` only after showing the commands and receiving confirmation, never in production. Always restores.
- `python scripts/alert_review.py --prometheus <url> --rules observability/ --log observability/oncall-log.yaml` — reads the alert history: incidents per shift, verdict per alert. `--handoff 12h` prepares the handoff; `--backtest observability/alerts` counts how often the rules would have fired; `--from <file>` reads a saved answer of the API. Read-only; exits with 1 if a shift is above the limit, 2 if nothing could be measured.
- `python scripts/investigate.py --alert <name> --prometheus <url> [--at <moment>]` — runs the first checks of the alert and shows which hypotheses match. Read-only: the action of each check is text. `--validate <folder>` checks only the files.
- `python scripts/readiness.py observability/ --service <name>` — readiness for on-call, from the lints and the team's answers. Exits with 1 if not ready.
  The first two read Prometheus-compatible APIs; the token goes in `PROMETHEUS_TOKEN`, never in the command.
- `python scripts/grafana_apply.py --path observability/` — **dry-run by default**: shows CREATE/UPDATE/UNCHANGED/CONFLICT for folders, dashboards, templates, contact points and rules, in the right order. Only run with `--apply` after showing the dry-run and receiving explicit confirmation; staging before production. `--include-policies` only if the file owns the notification policy tree (it is replaced entirely). `--force` overwrites dashboards edited in the UI — ask for specific confirmation.
- `python scripts/gen_dashboard.py observability/dashboards/<service>.dashboard.yaml` — generates the standard service dashboard (`dashboards/grafana/<uid>.json`) with the **Grafana Foundation SDK**, from the YAML and the OpenSLO SLOs. RED per endpoint inbound, per consumer and per client (`convention: otel | micrometer`, `kind: feign`), with ready-made `runtime: jvm` and `kubernetes` blocks. `kind: shared` generates the two dashboards that serve every microservice; `kind: business`, the one of a business journey (volume, funnel, refusals, value, SLO status). Refuses proxy metrics and queries without the service filter (DSH-07); warns about DSH-01/04/06/08 and MET-03. `--metrics <file or URL>` checks that metrics and labels exist; `--scan <src>` finds Feign clients left out. `--check` (CI) exits with 1 if the versioned JSON is out of date. **Exception to the standard library rule:** requires Python ≥ 3.11 and `pip install 'grafana-foundation-sdk~=0.0.22'` — always with the pinned version: without it, pip installs an old release with an epoch (e.g. `1769699998!10.1.0`, for Grafana 10.1). Without the SDK, use `grafana-dashboard.json` as the base.
- Script tests: `python3 -m unittest discover -s scripts/tests` (the dashboard generation ones are skipped without the SDK).

## Final response format

- Files created or changed (paths).
- How to verify (command + what should appear) and what was actually verified.
- Pending decisions for the user.
- In `audit`: the report summary (count by severity + top 3).
- If an incident was mentioned: whether the affected flow is covered, and the metrics and alerts to create.
- If a problem reached production undetected: why each barrier let it through, this skill's audit and lints included, and what changes in each one (`not run`: the lint in the CI, with the step of `incidents.md` §5).

Artifacts (alerts, runbooks) follow the project's language; when in doubt, English. The conversation follows the user's language.

## When not to use

- Debugging a bug unrelated to telemetry → `debugging-wizard`.
- Vercel metrics with `@vercel/functions` → `vercel:custom-metrics`.
- Business data charts for a report (data warehouse data, spreadsheet, BI) → `dataviz`. A business dashboard in the observability backend, built from business metrics emitted by the service, belongs to this skill, but always separate from the service dashboard.
- CI/CD pipelines in general → `devops-engineer`.
- Injecting failures and applying resilience patterns (timeout, retry, circuit breaker, idempotency, outbox) → `resilience`.
