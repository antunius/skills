# Sentry

Focused on **errors** and **performance** (traces), strong on frontend and mobile. It is not an infrastructure metrics backend and does not replace SLOs/burn rate alerts — combine it with another backend for that.

## 0. Header

- **Checked in:** 2026-11 (from product knowledge; the OpenTelemetry integration and OTLP ingestion evolve — check the documentation).
- **Docs:** https://docs.sentry.io/ · https://docs.sentry.io/concepts/otlp/

## 1. Detect

`SENTRY_DSN`, `@sentry/*`, `sentry-sdk`, `sentry-java`, `Sentry` (.NET/Swift/Android) packages, `sentry.properties`, source map/symbol upload plugin in the build.

## 2. Sending

- **Sentry SDK** (default): captures errors, performance, releases; in several languages it is built on top of OTel (e.g. JavaScript from v8 on) — share the `TracerProvider` instead of running two SDKs.
- **OTLP:** Sentry accepts OTLP traces on some plans/languages — check.
- **Source maps, dSYM, R8 mapping:** upload in the build (`sentry-cli` or plugins) — essential (`FE-02`).

## 3. Data model peculiarities

- **Issues:** errors grouped by fingerprint; attributes as tags (high cardinality has per-tag limits).
- **Releases and environments:** `service.version` → release; `deployment.environment.name` → environment.
- **Propagation:** the SDK uses `sentry-trace` + `baggage`; to interoperate with OTel services, enable W3C propagation (`traceparent`) if the SDK supports it in your version — check — and restrict it to your own domains (`tracePropagationTargets`).
- **Privacy:** `sendDefaultPii` off by default; server-side data scrubbing; session replay with masking (`FE-03`).

## 4. Query recipes

| Question | Where |
|---|---|
| Error rate, new errors per release | Issues (`release:`, `is:unresolved` filters, "first seen") and Releases (crash-free) |
| p95/p99 per route/transaction | Performance / Insights (`transaction:"/checkout"`) |
| Traces by attribute | Trace Explorer with span filters |
| Logs of a trace | Sentry Logs (if enabled) or a link to the logs backend by `trace_id` |
| Crash-free sessions/users | Releases |
| Web Vitals | Insights → Web Vitals (p75) |

Cardinality and SLI/burn rate: outside Sentry's focus.

## 5. SLO and alerts

- **Issue alerts** (new error, regression, frequency) and **metric alerts** (error rate, latency, crash-free) with actions (Slack, PagerDuty, e-mail).
- A new error after a deploy (`alerting.md`, section 11) is a natural use case for Sentry.
- Formal SLOs: in another backend.
- **How to apply:** Terraform (`jianyuan/sentry` provider, community maintained) for projects and alert rules; or the Sentry API — outside v1 of the skill.

## 6. Dashboards

Sentry dashboards (error and performance widgets); for the standard service dashboard, use the main backend.

## 7. Cost and usage

Billed by **error events**, **spans/transactions**, replays and attachments; control it with `sampleRate`/`tracesSampleRate`, filters (`beforeSend`, inbound filters) and quotas per project (spike protection).

## 8. Limits and pitfalls

- Two SDKs (Sentry + OTel) instrumenting HTTP without sharing the provider → duplicated spans and headers.
- Broad `tracePropagationTargets` → headers sent to third parties.
- No source map/symbol upload → useless stack traces.
- Using Sentry as the only backend monitoring: saturation metrics and SLOs are missing.
