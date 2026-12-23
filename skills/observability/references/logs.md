# Logs

Read in the `instrument`, `audit` and `debug` modes. Goal: logs you can query, correlate with traces and afford.

## Contents
1. Structured format
2. Levels
3. What to log and what not to log
4. Wide event per request
5. Correlation
6. How to ship them
7. Exceptions
8. PII and secrets
9. Volume and cost
10. Testing
11. Anti-patterns

## 1. Structured format

- **JSON in production**; human-readable format (colored text) only in development, decided by configuration.
- **One line per event.** No multiline logs: each extra line becomes a separate event in the backend, without context.
- **Standard fields:**

| Field | Content |
|---|---|
| `timestamp` | RFC 3339 in UTC, with milliseconds or finer |
| `severity` | level (section 2) |
| `body` / `msg` | **constant** message |
| `trace_id`, `span_id` | injected automatically (section 5) |
| `event.name` | stable event name when useful (`payment.authorized`) |
| resource | `service.name`, `service.version`, `deployment.environment.name` (by the pipeline or the logger) |
| attributes | event context, with the names from `attributes.md` |

**Constant message, variables in fields.** The message is what you group and count by; if it changes on every event, you cannot group.

```
# bad
log.error(f"user 42 failed to pay 99.90 with card ending 4242")

# good
log.error("payment failed", user_id="42", amount=99.90, currency="BRL",
          payment_method="card", error_type="card_declined")
```

## 2. Levels

| Level | Meaning | Who acts |
|---|---|---|
| `ERROR` | something failed and someone needs to look (but not necessarily now) | owning team, on a business day — **the alert that wakes someone up comes from metrics**, not from logs |
| `WARN` | degradation, recovery, fallback usage, suspicious configuration | reviewed during investigation/trend analysis |
| `INFO` | lifecycle (start, effective config, shutdown), relevant business events, wide event per request | nobody in real time |
| `DEBUG` | development detail | **off in production**; can be turned on at runtime for a short time |

Equivalence with the OTel `SeverityNumber`: DEBUG 5–8, INFO 9–12, WARN 13–16, ERROR 17–20, FATAL 21–24.

Allow the level to be changed at runtime (environment variable + reload, protected admin endpoint, or flag) to investigate without a redeploy — and change it back afterwards.

## 3. What to log and what not to log

**Log:**
- process start with the effective configuration (no secrets) and version;
- state changes (circuit breaker opened, connection restored, leader elected);
- failures in outbound calls (once, with the `error.type`);
- relevant business events that do not fit in a metric (order 123 changed to "shipped");
- degradation and recovery.

**Do not log:**
- success inside hot loops ("processed item 1/100000");
- health checks and readiness probes;
- full request/response payloads;
- the same thing in several layers (`errors.md`, section 5);
- what is already a metric ("request took 120 ms" for every request — that is the histogram or the wide event).

## 4. Wide event per request

Instead of 10 loose logs throughout a request, build **one rich line** at the end (canonical log line), accumulating context during processing:

```json
{"timestamp":"2026-11-30T12:00:00.123Z","severity":"INFO","msg":"request completed",
 "trace_id":"4bf92f…","span_id":"00f067…",
 "http.request.method":"POST","http.route":"/checkout","http.response.status_code":200,
 "duration_ms":184,"user.id":"u_81","tenant.id":"t_9","tenant.tier":"pro",
 "checkout.cart.items_count":3,"checkout.payment.method":"pix","db.calls":4,"cache.hits":2,
 "feature_flag.new_pricing":"on","service.version":"1.42.0"}
```

- `INFO` level, same field names as the span (`coverage.md`), so queries can be crossed.
- **Sample the successes; keep 100% of the errors and slow requests** (above a threshold, e.g. the SLO threshold).
- If the project already has full tracing and the backend can query spans as events (Honeycomb, Tempo/TraceQL, Datadog), a well-attributed root span can play this role; in that case, do not duplicate.

## 5. Correlation

- `trace_id` and `span_id` go in every log emitted inside a span, **through the OTel log bridge/appender or the logger integration**, never assembled by hand (by hand, someone forgets).
- Request context (`user.id`, `tenant.id`) follows the processing through the language's mechanism: MDC (Java), contextvars (Python), AsyncLocalStorage (Node), `context.Context` (Go), `Logger.metadata` (Elixir). Code in `languages/`.
- Use the same attribute names as in `attributes.md` — `user.id` in the log and `userId` on the span prevent crossing them.

## 6. How to ship them

| Path | How | When |
|---|---|---|
| **stdout + Collector `filelog`** | the app writes JSON to stdout; the Collector (or the cluster agent) reads the container files | **default for a new project**: the log survives if the exporter or the network goes down, and the app does not depend on the pipeline |
| **OTLP log bridge** | the app's logger sends through the OTel SDK straight to the Collector/backend | serverless, or an environment without a collection agent |
| **Vendor agent** | Datadog Agent, Fluent Bit, Alloy… | when the project already uses it — keep it |

In an existing project, keep the current path. With stdout, make sure the JSON has `trace_id` (through the logger integration) and that the Collector parses it (`json_parser`) and maps severity and timestamp.

## 7. Exceptions

- Log **once, at the edge** (`errors.md`, section 5).
- Whole stack trace **in a single field** (`exception.stacktrace`), with `exception.type` and `exception.message` separate.
- `error.type` with the same value used on the metric and the span.

## 8. PII and secrets

Telemetry is copied to backends, exports, tickets and screenshots. What leaked does not come back.

- **Never log:** passwords, tokens, API keys, `Authorization`, cookies, card numbers, CVV, CPF/identity documents, private message content, health data.
- **Prefer an allowlist to a blocklist:** log explicitly chosen fields instead of serializing whole objects and trying to remove what is sensitive — the blocklist always misses a new field.
- **Redaction at the source** (in the logger/serializer) and the Collector's `redaction`/`transform` processor as a **second barrier** (`collector.md`).
- **Pseudonymization:** when you need to correlate a user without exposing the identifier, use a hash with a stable salt (the same user generates the same hash).
- **Retention** aligned with LGPD/GDPR: operational logs for days/weeks; a deletion request must be feasible.
- E-mail and IP are personal data: only when necessary and with short retention.

## 9. Volume and cost

- Sample high-volume `INFO` (success wide events); keep 100% of `ERROR`.
- Limit and deduplicate repeated errors (same `error.type` + same point: one log with a count every N seconds, instead of 10 thousand identical lines).
- Retention per level and per environment (short in dev).
- **Do not use logs to count** — a count is a counter (`signals.md`). A counting query over logs is expensive and slow.
- Cost details: `cost-and-cardinality.md`.

## 10. Testing

- The log comes out as **valid JSON**, one line per event.
- Inside a span, `trace_id` and `span_id` are filled in and match the exported span.
- A known sensitive field (e.g. the `Authorization` header, a `password` field) shows up **redacted**.
- In the local stack, the log shows up in the backend and the log → trace link works.

## 11. Anti-patterns

Details in `anti-patterns.md`: `LOG-01` (message with interpolated variables), `LOG-02` (multiline), `LOG-03` (PII or secret), `LOG-04` (DEBUG in production), `LOG-05` (counting with logs), `LOG-06` (same event across several lines), `ERR-03` (logging and rethrowing).
