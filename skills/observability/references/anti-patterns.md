# Anti-pattern catalog

**Single source** of the anti-patterns; the other references only cite the IDs. Used by the `audit` mode as a checklist: walk through it by category, record each finding with ID, severity, `file:line` and fix in the report (`templates/audit-report.md` → `observability/audits/YYYY-MM-DD.md`). The `audit` goes through **all** categories; one that does not apply to the project (e.g. `LLM` without an LLM) gets a line saying so in the report. The other modes read only the categories they need.

## Severity

| Level | Criterion |
|---|---|
| **critical** | leaks PII or a secret, loses data, or blows up cost/cardinality |
| **high** | hides failures (an error that does not show, a broken trace, an alert that does not fire) or wakes someone up for no reason |
| **medium** | hinders the investigation or the SLO (average instead of percentile, no correlation) |
| **low** | hygiene and convention (name outside semconv, panel without a unit) |

Adjust the severity to the context when there is a reason (e.g. `MET-03` on a metric used in an SLO goes up to high) and say why.

## Index

- [MET — metrics](#met--metrics) · [ATR — attributes](#atr--attributes) · [ERR — errors](#err--errors) · [LOG — logs](#log--logs) · [TRC — tracing](#trc--tracing)
- [SLO](#slo) · [ALR — alerts](#alr--alerts) · [DSH — dashboards](#dsh--dashboards) · [COL — Collector](#col--collector) · [CST — cost](#cst--cost)
- [FE — frontend and mobile](#fe--frontend-and-mobile) · [ASY — asynchronous](#asy--asynchronous) · [LLM](#llm) · [INC — incidents](#inc--incidents)

---

## MET — metrics

**MET-01 · High cardinality in metric labels · critical**
- **Detect:** metric attributes with `id`, `user`, `email`, `uuid`, `session`, `request`, `url`, `path` (without a template), IP, timestamps, error messages; `lint_metrics.py`; series count in the backend.
- **Why:** every new value is a new series; cost and memory grow without limit and queries get slow.
- **Fix:** `orders.add(1, {"user_id": uid})` → `orders.add(1, {"tenant.tier": tier})` + `user.id` on the span. Source: `metrics.md`, `attributes.md`.

**MET-02 · Buckets in milliseconds with unit `s` · high**
- **Detect:** duration histogram in `s` without explicit buckets/View (the OTel SDK uses `0, 5, 10 … 10000`); percentiles "stuck" at 5 s or in the first bucket.
- **Why:** all latency falls in the first bucket; percentiles and latency SLOs are wrong with no visible error.
- **Fix:** semconv buckets `[0.005 … 10]` through advice or a View. Source: `metrics.md`.

**MET-03 · Average latency · medium**
- **Detect:** "average time" gauge/summary, panels and SLIs with `avg`, sum ÷ count as the main indicator.
- **Why:** the average hides the tail that users feel.
- **Fix:** histogram + p50/p95/p99 or a "proportion below the threshold" SLI. Source: `metrics.md`, `slo.md`.

**MET-04 · Summary instead of histogram · medium**
- **Detect:** summary type (Prometheus client), percentiles computed in the application.
- **Why:** does not aggregate across instances; you cannot pick another percentile later.
- **Fix:** histogram (explicit or exponential). Source: `metrics.md`.

**MET-05 · `_total` or unit written by hand with the OTel SDK · low** (with a direct Prometheus client, see `MET-08`/`MET-09`)
- **Detect:** names such as `orders_total`, `latency_seconds`, `payment.duration.ms` created through the OTel SDK.
- **Why:** the Prometheus exporter adds suffixes; it becomes `orders_total_total`; a unit in the name diverges from the metadata.
- **Fix:** `checkout.orders.created` with `unit="{order}"`. Source: `metrics.md`.

**MET-06 · Metric renamed without a migration plan · high**
- **Detect:** a diff that changes the name/attributes of a metric used in a dashboard or alert.
- **Why:** dashboards and alerts stop working silently (an alert without data does not fire).
- **Fix:** emit both for a period, migrate the queries, remove the old one. Source: `metrics.md`.

**MET-07 · Wrong temporality for the backend · high**
- **Detect:** exporter with delta for Prometheus (or cumulative where the backend expects delta); charts with steps, zeros or absurd rates.
- **Why:** wrong values with no error reported.
- **Fix:** `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE` according to `backends/`. Source: `metrics.md`.

**MET-08 · Prometheus counter without `_total` · low**
- **Detect:** counters created with a Prometheus client (client_golang, prometheus_client, prom-client, simpleclient) whose name does not end in `_total`; `lint_metrics.py --scan`.
- **Why:** breaks the convention that tools and queries expect (`rate(x_total[5m])`); the OpenMetrics exporter may rename it by itself and diverge from dashboards.
- **Fix:** `orders_created` → `orders_created_total` (with a migration plan, `MET-06`). With the OTel SDK, on the contrary, never write `_total` (`MET-05`). Source: `metrics.md`.

**MET-09 · Non-base unit in the name (Prometheus client) · medium**
- **Detect:** names with `_ms`, `_milliseconds`, `_kb`, `_mb`; times measured with `.Milliseconds()`/integers.
- **Why:** Prometheus uses base units (seconds, bytes); mixing ms and s produces wrong dashboards and SLOs, and `Milliseconds()` truncates everything below 1 ms to 0.
- **Fix:** `orders_request_latency_ms` → `orders_request_duration_seconds` observing `time.Since(start).Seconds()`. Source: `metrics.md`.

**MET-10 · Micrometer Timer/DistributionSummary without a histogram · medium** (goes up to high if the metric feeds a latency SLO)
- **Detect:** `Timer.builder`, `registry.timer`, `@Timed` or `DistributionSummary` without `publishPercentileHistogram()`, `@Timed(histogram = true)` or `management.metrics.distribution.percentiles-histogram.<name>=true`; `/actuator/prometheus` shows only `_count`, `_sum` and `_max`, no `_bucket`; `lint_metrics.py --scan`.
- **Why:** without buckets there is no p95/p99 in the backend and no "proportion below the threshold" SLI; `_max` is the maximum of a short window and is misleading.
- **Fix:** `Timer.builder("checkout.payment.duration").register(r)` → `.publishPercentileHistogram().serviceLevelObjectives(Duration.ofMillis(300))` (a bucket at the SLO threshold), or enable it through a property. Source: `metrics.md`, `languages/java-kotlin.md`.

**MET-11 · Same metric with different tag sets · high**
- **Detect:** the same name registered in different places with different tag keys (`registry.counter("x", "method", m)` and `registry.counter("x", "method", m, "channel", c)`); an error or warning from the Prometheus registry in the log ("Prometheus requires that all meters with the same name have the same set of tag keys"); series that disappear; `lint_metrics.py --scan`.
- **Why:** Prometheus requires the same keys for every series of a name; the registration that arrives later is rejected or dropped with no error in the request — the metric seems to be emitted, but part of the data never arrives.
- **Fix:** a single creation point (field/bean) with all the keys; when a value does not apply, use a fixed value (`"none"`) instead of omitting the tag. Applies to any Prometheus client. Source: `metrics.md`.

**MET-12 · Critical journey without a metric · high**
- **Detect:** journey in `critical-journeys.yaml` without `metric`; critical entry point in `coverage.md` with ❌ in Metric; metric listed but missing from `/metrics`.
- **Why:** nobody can tell whether it works; no SLO or alert is possible.
- **Fix:** instrument the operation (and the outcome, when "answered" is not "done") before any SLO or alert. Source: `critical-journeys.md` §2.

## ATR — attributes

**ATR-01 · Raw path in `http.route` · critical**
- **Detect:** route built from the URL, fallback to the path when no route matched, custom middleware that uses `request.path`.
- **Why:** IDs in the route and scanners (`/wp-admin`, `/.env`) create unlimited series.
- **Fix:** router template (`/users/{id}`); with no matched route, empty attribute. Source: `attributes.md`, `coverage.md`.

**ATR-02 · `error.type` with open values · critical**
- **Detect:** `error.type` receiving `str(exception)`, an error message, text from the response body.
- **Why:** messages contain IDs and values; unlimited cardinality and possible PII.
- **Fix:** status as a string, qualified class name, `timeout`, `_OTHER`. Source: `errors.md`.

**ATR-03 · Tag name outside the convention or inconsistent · medium**
- **Detect:** key that breaks the convention of the client in use (OTel and Micrometer: lowercase, dots between namespaces, `snake_case` inside them; Prometheus client: `snake_case`), such as `paymentMethod` or `Status`; the same concept with more than one spelling (`userId`, `user_id`, `user.id`), in one project or across services; key outside the catalog; values `HIT`/`hit`/`true`; `lint_metrics.py --scan --inventory`. Check **every** tag of **every** metric, not a sample.
- **Why:** queries and links between signals break at the boundaries.
- **Fix:** `observability/attributes.yaml` catalog + lint. Source: `attributes.md`.

**ATR-04 · Custom attribute that duplicates semconv · low**
- **Detect:** `http.status`, `httpMethod`, `db_name`, `queue` instead of the standard names. The names the client itself uses by default (`method`, `uri`, `status`, `outcome` in Micrometer; `method`, `code` in Prometheus) are not findings outside the OTel SDK.
- **Why:** tools and ready-made dashboards do not recognize it.
- **Fix:** `http.response.status_code`, `http.request.method`, `db.namespace`, `messaging.destination.name`. Source: `attributes.md`.

**ATR-05 · Required tag missing · high**
- **Detect:** compare the tags of each metric with the expected set: `templates/required-tags.yaml` for standard metrics (HTTP server and client, database, messaging, gRPC, LLM), `metrics.yaml` for the service's own, plus service, environment and version on all of them. `lint_metrics.py --exposition <url of /metrics>` is the only way to see the tags of library metrics; `--scan` covers the ones created in the code. A tag that only exists in some cases (`error.type`) and was never seen is "not verified": cause the case and look again.
- **Why:** without the route you cannot tell which endpoint is slow; without `error.type`, what broke; without the environment, staging mixes with production. The gap only shows up in the middle of the incident.
- **Fix:** enable the tag in the instrumentation (observation convention, `MeterFilter`, View) or in the common tags (`management.metrics.tags.*`, `OTEL_RESOURCE_ATTRIBUTES`). Adding a tag creates new series: estimate the cost and check the queries that aggregate without `by`. Source: `coverage.md` §4, `attributes.md`.

## ERR — errors

**ERR-01 · 4xx counted as a server error · high**
- **Detect:** span status `Error` or `error.type` for 4xx on `SERVER` spans; error rate/SLI including 4xx.
- **Why:** a user error consumes error budget and fires alerts with nothing to fix.
- **Fix:** inbound: only 5xx; outbound: 4xx and 5xx. Source: `errors.md`.

**ERR-02 · Business error consuming error budget · high**
- **Detect:** domain exceptions (payment declined, validation) marking the span as an error or going into `error.type`.
- **Why:** the SLO mixes "the system failed" with "the answer was no".
- **Fix:** business metric with a limited reason; outside the SLI. Source: `errors.md`.

**ERR-03 · Logging and rethrowing at every layer · medium**
- **Detect:** `catch` that does `log.error(...)` and `raise/throw` in repository, service and handler.
- **Why:** several logs for one error, inflated counts, logs without `trace_id`.
- **Fix:** log once, at the edge; inner layers add context to the span. Source: `errors.md`, `logs.md`.

**ERR-04 · Empty `catch` or swallowed error · high**
- **Detect:** `catch {}`, `except: pass`, `_ = err`, fallback to a default value without recording it.
- **Why:** the failure disappears from telemetry; nobody knows the fallback is being used.
- **Fix:** counter + span event + log once; if it is expected, document it. Source: `errors.md`.

**ERR-05 · Retries hiding failures · high**
- **Detect:** client with automatic retry and no span per attempt or attempts metric.
- **Why:** a degraded dependency shows up as "slow success" or not at all.
- **Fix:** span per attempt with `http.request.resend_count`; metrics for the final result and for the attempts. Source: `errors.md`.

**ERR-06 · GraphQL `200` with `errors[]` counted as success · high**
- **Detect:** GraphQL server/client (or batch/webhook) that only looks at the HTTP status.
- **Why:** real failures stay invisible in the metrics and the SLO.
- **Fix:** inspect the body; record the error on the span and in the metric. Source: `errors.md`.

## LOG — logs

**LOG-01 · Message with interpolated variables · medium**
- **Detect:** f-strings, `+`, `String.format`, template literals inside the log message.
- **Why:** impossible to group and count by message; data mixed with text.
- **Fix:** constant message + structured fields. Source: `logs.md`.

**LOG-02 · Multiline log · medium**
- **Detect:** stack trace printed with `printStackTrace`/`print`, plain-text logs in production.
- **Why:** each line becomes a separate event, without context or `trace_id`.
- **Fix:** JSON, one line per event, stack in `exception.stacktrace`. Source: `logs.md`.

**LOG-03 · PII or secret in telemetry · critical**
- **Detect:** logs/attributes with `password`, `token`, `authorization`, `cookie`, `cpf`, `card`, e-mail; serialization of whole objects (request, user); URL with query.
- **Why:** telemetry is copied to many places; irreversible leak and an LGPD/GDPR problem.
- **Fix:** field allowlist, redaction at the source + Collector. Source: `logs.md`, `collector.md`.

**LOG-04 · DEBUG in production · high**
- **Detect:** default level `DEBUG`/`TRACE` in the production config; disproportionate log volume.
- **Why:** cost and noise; sometimes leaks data that should only appear in dev.
- **Fix:** `INFO` in production, runtime level change for a limited time. Source: `logs.md`.

**LOG-05 · Counting things with logs · medium**
- **Detect:** dashboards/alerts based on counting log lines; batch tracked only by "processed successfully".
- **Why:** expensive, slow and fragile (the message changed, the count broke); absence does not alert.
- **Fix:** counter/histogram; last-success gauge for jobs. Source: `signals.md`.

**LOG-06 · Same event across several lines · low**
- **Detect:** a sequence of logs "starting…", "step 1…", "done" for one operation.
- **Why:** volume and noise; scattered context.
- **Fix:** one wide event at the end or a span with events. Source: `logs.md`.

## TRC — tracing

**TRC-01 · High-cardinality span name · high**
- **Detect:** IDs, full URLs, SQL with values in the span name.
- **Why:** backends group and generate metrics by name; it blows up cardinality and prevents grouping.
- **Fix:** `GET /users/{id}`, `order.process` + attributes. Source: `tracing.md`.

**TRC-02 · Broken context propagation · high**
- **Detect:** traces that end at a service/queue; orphan spans; thread/executor/callback without context; proxy that does not forward headers.
- **Why:** the investigation stops at the boundary, exactly where the problem usually is.
- **Fix:** broken-trace checklist in `tracing.md`; queues in `async-and-batch.md`.

**TRC-03 · Synchronous span processor in production · high**
- **Detect:** `SimpleSpanProcessor` (or equivalent) outside tests.
- **Why:** exports on the request thread; adds latency, and network failures become slowness.
- **Fix:** `BatchSpanProcessor`. Source: `tracing.md`.

**TRC-04 · 100% of traces in production without sampling · critical**
- **Detect:** `always_on` sampler in production with no tail sampling after it; disproportionate span volume.
- **Why:** cost grows linearly with traffic.
- **Fix:** tail sampling at the gateway or `parentbased_traceidratio`. Source: `tracing.md`, `collector.md`.

**TRC-05 · `spanmetrics` computed after sampling · high**
- **Detect:** `spanmetrics` connector in a pipeline after `tail_sampling`/`probabilistic_sampler`.
- **Why:** derived rates and counts come out N times smaller.
- **Fix:** derive metrics before sampling. Source: `collector.md`.

**TRC-06 · Trusting the `traceparent` that comes from the internet · medium**
- **Detect:** public endpoints continuing the trace received from the client without restriction.
- **Why:** clients can force sampling (cost) and inject IDs.
- **Fix:** new trace at the edge with a link to the received one. Source: `tracing.md`.

**TRC-07 · `traceparent`/`baggage` sent to third parties · high**
- **Detect:** HTTP client/fetch instrumentation propagating to every domain.
- **Why:** leaks identifiers and, with baggage, internal data; may break third-party CORS.
- **Fix:** propagate only to internal domains. Source: `tracing.md`, `frontend-mobile.md`.

## SLO

**SLO-01 · SLO on CPU or memory · medium**
- **Detect:** `slo.yaml`/objectives based on resource usage.
- **Why:** users do not feel CPU; the SLO does not reflect the experience.
- **Fix:** journey SLI (availability, latency). Source: `slo.md`.

**SLO-02 · 100% target · medium**
- **Detect:** `target: 1` or "zero errors".
- **Why:** zero budget: any failure violates it; impossible to operate and evolve.
- **Fix:** target based on data. Source: `slo.md`.

**SLO-03 · Too many SLOs · low**
- **Detect:** dozens of SLOs per service, one per route regardless of importance. One per **critical journey** is right; a single one for everything is `SLO-06`.
- **Why:** nobody follows them; multiplied alerts.
- **Fix:** 3–5 per service, per journey. Source: `slo.md`.

**SLO-04 · Latency threshold off a bucket boundary · medium**
- **Detect:** SLI "< 800 ms" with buckets `…0.75, 1…`.
- **Why:** interpolated value; imprecise SLI.
- **Fix:** threshold on a boundary, or a bucket added through a View. Source: `slo.md`, `metrics.md`.

**SLO-05 · Target without historical data · medium**
- **Detect:** target defined without prior measurement and not marked as provisional.
- **Why:** target too loose (useless) or too tight (constant alerts).
- **Fix:** provisional SLO for 2–4 weeks, alerts as tickets. Source: `slo.md`.

**SLO-06 · One SLO for the whole service · high**
- **Detect:** SLI without a route, operation or queue filter; a single SLO file named after the service; critical entry point in `coverage.md` without an SLO; `lint_rules.py --summary`.
- **Why:** the endpoint with the most traffic hides the others; the checkout can be 100% down with the SLO green, and the alert does not say which journey broke.
- **Fix:** list the journeys and write 3–5 SLOs, one per critical journey, with the operation filter. Source: `slo.md` §9.

**SLO-07 · SLI measured at the proxy instead of the service · high**
- **Detect:** SLO queries with `haproxy_*`, `nginx_*`, `traefik_*`, `envoy_*`, `istio_*`, ALB/ELB, including through recording rules; `lint_rules.py`.
- **Why:** it mixes backends, does not know the route or `error.type`, and hides that the service is not instrumented.
- **Fix:** the service's metric (`http.server.request.duration` or `http_server_requests_seconds`) with the operation filter; without it, instrument first. Source: `slo.md` §3.

**SLO-08 · Critical journeys chosen without the user · medium**
- **Detect:** no `critical-journeys.yaml`, or `confirmed: false`.
- **Why:** the code shows traffic, not importance; the journey that hurts most may be left without an alert.
- **Fix:** propose the list, ask, record the answer. Source: `critical-journeys.md` §1.

## ALR — alerts

**ALR-01 · Page on a cause (e.g. CPU > 80%) · high**
- **Detect:** page alerts on CPU, memory, pod count, unrelated to a symptom.
- **Why:** wakes someone up without user impact; trains people to ignore alerts.
- **Fix:** SLO burn rate; cause only when the failure is imminent (disk forecast). Source: `alerting.md`.

**ALR-02 · Alert without a runbook or an owner · high**
- **Detect:** rules without `runbook_url` or without a `team` label; empty runbooks.
- **Why:** whoever gets it at 3 a.m. does not know what to do or whom to escalate to.
- **Fix:** runbook per alert, `team` label. Source: `alerting.md`.

**ALR-03 · Flapping · high**
- **Detect:** alert that fires and resolves several times per hour; rule without `for`.
- **Why:** noise and fatigue.
- **Fix:** `for`, double windows, hysteresis. Source: `alerting.md`.

**ALR-04 · No minimum traffic volume · high**
- **Detect:** error rate/burn rate alert without a condition on the minimum number of events.
- **Why:** 1 failure in 1 request at night becomes "100% errors" and wakes someone up.
- **Fix:** `AND events in the window > N`. Source: `alerting.md`.

**ALR-05 · One incident generating dozens of alerts · high**
- **Detect:** incident history with many simultaneous alerts; no inhibition/grouping.
- **Why:** the cause gets lost in the noise.
- **Fix:** grouping, inhibition by dependency, alerting on the symptom. Source: `alerting.md`.

**ALR-06 · Job that did not run without an absence alert · high**
- **Detect:** cron/batch without a last-success gauge or heartbeat.
- **Why:** the most common job failure is not running — and that generates no error.
- **Fix:** last-success gauge + alert `now − last success > interval × N`. Source: `async-and-batch.md`.

**ALR-09 · Service without an absence alert · high**
- **Detect:** no rule with `up == 0`, `absent()`/`absent_over_time()` (or the vendor's "no data"/"loss of signal") for the service; alerts only on rate/latency.
- **Why:** if the service or the collection goes down, the series disappear — and rate alerts over nonexistent series **do not fire**. The worst incident stays silent.
- **Fix:** telemetry absence alert (`absent_over_time(target_info{job="x"}[10m])` or `up == 0`) + pipeline watchdog. Source: `alerting.md` (section 5), `templates/alert-rules.yaml`.

**ALR-07 · Legacy Teams webhook (Office 365 Connector) · high**
- **Detect:** `webhook.office.com/webhookb2/…` URLs in contact points, Alertmanager (`msteams_configs`) or environment variables.
- **Why:** the connectors were retired by Microsoft; notifications silently stop arriving.
- **Fix:** Workflows webhook (Power Automate) per channel + `teams` contact point / `msteamsv2_configs`; fire/resolve test. Source: `alerting.md`, `backends/prometheus-grafana.md`.

**ALR-08 · Page sent to chat only · high**
- **Detect:** `severity=page` rules routed only to Teams/Slack.
- **Why:** chat wakes nobody up; the incident waits until someone looks at the channel.
- **Fix:** on-call tool for pages; chat as a copy (`continue: true`). Source: `alerting.md`.

**ALR-10 · Service alert based on the proxy · high**
- **Detect:** alert with an HAProxy/ingress/mesh/ALB metric without the label `signal_source: proxy`; burn rate derived from the proxy; proxy query without the backend filter; `lint_rules.py`.
- **Why:** it fires for another service's problem and does not fire for a single broken endpoint; it does not say what to fix.
- **Fix:** alert on the service's metric; the proxy only for what the service cannot see (no backend available), labeled and filtered. Source: `alerting.md` §5.1.

**ALR-11 · SLO without a burn rate alert · high**
- **Detect:** SLO file without a rule that uses it; latency SLO forgotten because "there is already an availability alert"; `lint_rules.py --summary`.
- **Why:** the budget runs out and nobody is told: the SLO is only a drawing.
- **Fix:** one set of burn rate alerts per SLO (Sloth, Pyrra or `templates/alert-rules.yaml`). Source: `alerting.md` §3.

**ALR-12 · Critical journey without a zero alert · high**
- **Detect:** no rule compares the journey's volume with zero; `== 0` without `or vector(0)` (does not fire when the series disappears); `lint_rules.py`.
- **Why:** without requests there is no error rate: the burn rate stays silent while nobody can buy, and the absence alert sees a healthy process.
- **Fix:** zero compared with what is expected at that time, with the queue, or a synthetic probe. Source: `critical-journeys.md` §4, `templates/critical-journeys.rules.yaml`.

**ALR-13 · Extreme failure of a critical journey without an alert · high**
- **Detect:** case of `critical-journeys.md` §3 without an alert labeled `journey` + `failure_case` and without a reason in `not_applicable`; `lint_rules.py --summary`.
- **Why:** 100% errors at low volume, answers without a result, stuck queues or records, diverging systems and a partial drop of the result do not show in the burn rate.
- **Fix:** one alert per case, or the written reason. Source: `critical-journeys.md` §3.

**ALR-14 · Failure case alert without tests · medium**
- **Detect:** alert with `failure_case` without a "fires" and a "does not fire" case in the `promtool` tests; `lint_rules.py`.
- **Why:** it guards a rare situation; a wrong label is only discovered in the incident.
- **Fix:** both cases, and the drill when there is a test environment. Source: `critical-journeys.md` §6.

**ALR-15 · Alert that fires and nobody acts · high**
- **Detect:** `alert_review.py` with the log: accurate, and no action in any answer. Without a log, it is only "possible noise".
- **Why:** it interrupts for nothing; the person learns to dismiss it, and dismisses the next one, which mattered.
- **Fix:** page → ticket, ticket → info or delete. On a critical journey or an SLO, tune it instead. Source: `oncall.md` §2.

**ALR-16 · Page turned on without proof · medium**
- **Detect:** a new `severity: page` without a backtest, a trial or "fires" and "does not fire" tests; `alert_review.py` shows pages that never fired and have no tests.
- **Why:** nobody knows whether it catches the problem or how often it lies until it wakes someone up.
- **Fix:** tests + `--backtest`; without a week of history, a week as a ticket. Source: `oncall.md` §4.

**ALR-17 · Page without first checks that run · low**
- **Detect:** no `*.checks.yaml` names the alert; `lint_rules.py`.
- **Why:** the first ten minutes go into typing queries by hand, at night, and each person skips a different one.
- **Fix:** one check per known hypothesis, proven against a past incident. Source: `investigation.md`.

## DSH — dashboards

**DSH-01 · More than ~20 panels · low**
- **Detect:** dashboard with dozens of panels and no hierarchy.
- **Why:** nobody finds what matters under pressure.
- **Fix:** standard dashboard + component/debug dashboards with links. Source: `dashboards.md`.

**DSH-02 · Mixed environments · medium**
- **Detect:** charts without a `deployment.environment.name` filter; "All" option in the environment variable.
- **Why:** staging traffic distorts production.
- **Fix:** `env` variable defaulting to `production`. Source: `dashboards.md`.

**DSH-03 · Panel without a unit · low**
- **Detect:** axes with no unit defined.
- **Why:** "0.3" could be seconds, minutes or a percentage.
- **Fix:** unit on every panel. Source: `dashboards.md`.

**DSH-04 · Count without a rate · medium**
- **Detect:** cumulative counter plotted as a raw value; errors as an absolute count.
- **Why:** a line that always goes up, meaningless; a count does not compare across times of day.
- **Fix:** `rate`/derivative; errors as a proportion. Source: `dashboards.md`.

**DSH-05 · Edited only in the UI · low**
- **Detect:** dashboards without a version in `observability/dashboards/`; difference between the file and the backend.
- **Why:** changes get lost or overwritten.
- **Fix:** dashboard as code; export and version. Source: `dashboards.md`.

**DSH-06 · Business and service in the same dashboard · medium**
- **Detect:** service dashboard (`<service>-overview`, RED/USE/SLO) with panels for domain metrics (orders, conversion, revenue, declines, logins); or business dashboard with RED, saturation, pools or CPU; dashboard without a single question and audience.
- **Why:** the service dashboard stops being the same across all services and on-call wastes time on noise; product people cannot read p99. A business error (a decline) next to the error rate looks like an incident.
- **Fix:** two dashboards, each with its own owner, audience, folder and tags, connected by a link with `keepTime` and the same annotations and variables. A business metric that is a journey SLI goes in the service dashboard as an SLO, not as a panel. Source: `dashboards.md` §7.

**DSH-07 · Panel that is not about the service · high**
- **Detect:** query with `haproxy_*`, `nginx_*`, `envoy_*`, `istio_*`, ALB; metric without a service filter; panel nobody can tie to the dashboard's question; metric that does not exist (empty panel). `lint_rules.py` reads the dashboards' JSON.
- **Why:** it shows the traffic of the whole application as if it were the service's; on-call investigates the wrong thing.
- **Fix:** the service's metric with its filter; the proxy gets its own dashboard, with a link. Source: `dashboards.md` §2.

**DSH-08 · RED per endpoint missing · high**
- **Detect:** rate, error rate or latency only as a total of the service; `@FeignClient`, HTTP client, database or queue without its three signals per endpoint; `lint_rules.py` and `gen_dashboard.py --scan src --metrics <url>`.
- **Why:** it is the minimum to answer "which endpoint broke, and because of which call?".
- **Fix:** rate, error rate and p95/p99 per endpoint, inbound and for each client; if the metric is missing, instrument it. Source: `dashboards.md` §2.

**DSH-09 · Panel that answers no question · medium**
- **Detect:** a description that does not start with a question (`gen_dashboard.py` warns in the panels of the YAML); a total that says something is wrong but not where or why, e.g. "errors by status" of the whole service (`500: 1.2 req/s`); a chart after which nobody does anything.
- **Why:** on-call reads it, learns nothing and goes to the next one; each one like this hides those that matter.
- **Fix:** write the question and the action. Break it down by what identifies the culprit (endpoint, cause, pod), merge it into the table that already answers it, or remove it. Source: `dashboards.md` §3.

## COL — Collector

**COL-01 · No `memory_limiter` or out of order · critical**
- **Detect:** pipelines without `memory_limiter` or with it after other processors.
- **Why:** a traffic spike takes the Collector down by OOM and all in-memory data is lost.
- **Fix:** `memory_limiter` first, `batch` last. Source: `collector.md`.

**COL-02 · Ports 4317/4318 exposed to the internet · critical**
- **Detect:** OTLP receiver on `0.0.0.0` with a public Service/LoadBalancer, without authentication.
- **Why:** anyone can send data (cost, pollution, injection).
- **Fix:** internal network, TLS and authentication; dedicated public endpoint for RUM. Source: `collector.md`.

**COL-03 · No persistent queue · high**
- **Detect:** exporters without `sending_queue` with `storage`.
- **Why:** a restart during a backend failure loses what was in memory.
- **Fix:** `file_storage` + `sending_queue.storage`. Source: `collector.md`.

**COL-04 · Alpha component in production · medium**
- **Detect:** components with development/alpha stability in the version used.
- **Why:** configuration and behavior may change without notice.
- **Fix:** stable alternative, or a documented, conscious acceptance. Source: `collector.md`.

**COL-05 · Tail sampling without `loadbalancing` · high**
- **Detect:** `tail_sampling` on several replicas without a `loadbalancing` exporter by `traceID` before it.
- **Why:** spans of the same trace land on different replicas; inconsistent decisions and incomplete traces.
- **Fix:** two tiers with `loadbalancing`. Source: `collector.md`.

## CST — cost

**CST-01 · Unused metric · medium**
- **Detect:** (with access to the backend) metrics not queried by dashboards, alerts or recording rules for N days.
- **Why:** cost without value.
- **Fix:** stop collecting (View/filter). Source: `cost-and-cardinality.md`.

**CST-02 · Histogram with too many buckets · medium**
- **Detect:** dozens of explicit buckets; buckets unrelated to SLOs.
- **Why:** every bucket multiplies the series.
- **Fix:** ~10–15 buckets aligned with the SLO, or an exponential histogram. Source: `metrics.md`, `cost-and-cardinality.md`.

**CST-03 · Dev sending to the production account · medium**
- **Detect:** same credentials/endpoint in every environment; `deployment.environment.name` missing.
- **Why:** mixed cost and data.
- **Fix:** credentials and destinations per environment. Source: `cost-and-cardinality.md`.

**CST-04 · No cardinality budget · medium**
- **Detect:** no `observability/budget.yaml` or review of new metrics.
- **Why:** explosions discovered on the bill.
- **Fix:** budget + lint in CI + explosion alert. Source: `cost-and-cardinality.md`.

## FE — frontend and mobile

**FE-01 · Averaged Web Vitals · medium**
- **Detect:** panels/SLIs with the average of LCP/INP/CLS.
- **Why:** hides users on bad devices and networks.
- **Fix:** p75 per route and device. Source: `frontend-mobile.md`.

**FE-02 · Errors without source maps / symbols · medium**
- **Detect:** minified stack traces; build without uploading source maps, dSYM or the R8 mapping.
- **Why:** unreadable errors, impossible to find the line.
- **Fix:** private upload in the build. Source: `frontend-mobile.md`.

**FE-03 · Session replay without masking · critical**
- **Detect:** replay enabled without masking inputs and text by default.
- **Why:** records passwords, documents and personal data.
- **Fix:** opt-in, full masking by default, consent. Source: `frontend-mobile.md`.

**FE-04 · Read key in the client · critical**
- **Detect:** API key with read/admin permission in the bundle or the app.
- **Why:** anyone can extract the key and read or delete data.
- **Fix:** write-only key with a rate limit, or a proxy. Source: `frontend-mobile.md`.

## ASY — asynchronous

**ASY-01 · Queue monitored only by size · high**
- **Detect:** alerts/panels with only the number of messages or offset lag.
- **Why:** size does not tell how long the user waits.
- **Fix:** age of the oldest message + end-to-end latency. Source: `async-and-batch.md`.

**ASY-02 · Short-lived process without a flush · critical**
- **Detect:** CLI, cron, batch or serverless function without `forceFlush`/`shutdown` at the end and on the error paths.
- **Why:** telemetry stays in the buffer and is lost; the failures are exactly what disappears.
- **Fix:** flush at the end, in the signal handler and in the global exception handler. Source: `async-and-batch.md`.

**ASY-03 · DLQ without an alert · high**
- **Detect:** DLQ configured without an inflow metric/alert.
- **Why:** messages lost silently.
- **Fix:** alert on inflow rate > 0 (ticket) with a reprocessing runbook. Source: `async-and-batch.md`.

**ASY-04 · Consumer not connected to the producer · high**
- **Detect:** consumer spans as roots without a link; context headers not injected/extracted.
- **Why:** the trace stops at the queue; you cannot tell where a problematic message came from.
- **Fix:** inject/extract context in the headers; child or link. Source: `async-and-batch.md`.

## LLM

**LLM-01 · Prompt and response logged by default · critical**
- **Detect:** content capture enabled without opt-in; prompts in logs/span attributes.
- **Why:** personal data, secrets and intellectual property in widely copied telemetry.
- **Fix:** opt-in, redaction, short retention, separate event. Source: `llm.md`.

**LLM-02 · Cost without attribution · medium**
- **Detect:** total cost only, without feature/model; or tenant/user as a metric label.
- **Why:** impossible to know what is spending; or cardinality explodes.
- **Fix:** metric per feature and model; tenant/user on span/log. Source: `llm.md`.

**LLM-03 · Provider 429 ignored · high**
- **Detect:** silent retries on 429 without a metric; no quota alert.
- **Why:** an exhausted quota shows up as slowness or an intermittent failure with no visible cause.
- **Fix:** `error.type="429"`, quota metric and alert. Source: `llm.md`, `errors.md`.

## INC — incidents

Only if the project keeps postmortems.

**INC-01 · Postmortem without actions, or action without an owner or a priority · high**
- **Detect:** the Actions table of `observability/incidents/*.md`; `lint_rules.py`.
- **Why:** what belongs to nobody is not done, and the same incident comes back.
- **Fix:** owner who accepted it, priority and a result anyone can check. Source: `incidents.md` §7.

**INC-02 · A customer noticed first and the detection did not change · high**
- **Detect:** "Detected by: customer" and no action that changes an alert or an SLO; `lint_rules.py`. An incident known to the team whose flow still has no metric or alert for that failure is the same finding.
- **Why:** the cause was fixed, but the next failure of that journey will also be reported by a customer.
- **Fix:** alert or SLO for the journey, and the metric it needs, proven with a backtest over the day of the incident. Source: `incidents.md` §4.

**INC-03 · Postmortem that blames a person · medium**
- **Detect:** names of people in the causes; "human error", "forgot", "did not pay attention" as a cause.
- **Why:** people hide facts when they fear the consequence, and the condition that allowed the mistake stays there.
- **Fix:** roles instead of names; what the system allowed and what would have caught it. Source: `incidents.md` §6.

**INC-04 · Postmortem that does not say why nothing caught it before · medium**
- **Detect:** no "Why nothing caught it before" table, an outcome that is not one of the list, or an outcome without evidence; `lint_rules.py`.
- **Why:** the problem is fixed, but the test, audit or alert that let it through stays the same and lets the next one through.
- **Fix:** one outcome per barrier, with the file or command that proves it, or `not verified`. Source: `incidents.md` §5.
