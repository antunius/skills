# Web frontend and mobile apps

Read in the `plan`, `instrument`, `slo` and `audit` modes when the project has a web frontend or a mobile app. Goal: observe the user's real experience, where network, device and privacy change the rules. This reference **measures**; optimizing performance (bundle, images, rendering) is the job of other skills.

## Contents
1. What changes compared with the backend
2. RUM on the web: Core Web Vitals
3. Frontend errors
4. Trace from frontend to backend
5. Mobile
6. Sessions, users and privacy
7. Frontend SLIs
8. Synthetic vs RUM
9. Tools
10. Cost
11. Dashboards
12. Anti-patterns

## 1. What changes compared with the backend

- The code runs on the **user's device**: unstable network, slow devices, unreliable clock, tab closed in the middle of sending.
- **Sampling is decided on the client**.
- **Everything that goes to the client is public.** The ingestion key must be **write-only** and rate limited, or sending goes through your own proxy/endpoint. Never a key that can read data or access the vendor's API.
- Huge and noisy volume (bots, extensions, old browsers).

## 2. RUM on the web: Core Web Vitals

RUM (*real user monitoring*) measures the experience of real users.

| Metric | What it measures | "Good" (p75) |
|---|---|---|
| **LCP** (Largest Contentful Paint) | how long the largest visible element takes to appear | ≤ 2.5 s |
| **INP** (Interaction to Next Paint) | how long the page takes to respond to clicks and taps | ≤ 200 ms |
| **CLS** (Cumulative Layout Shift) | how much the layout jumps while loading | ≤ 0.1 |
| TTFB | time to the first byte from the server | ≤ 0.8 s |
| FCP | time to the first content on screen | ≤ 1.8 s |

- **The standard is p75**, never the average: the average hides mobile users on bad networks.
- Collect with the `web-vitals` library (or the RUM SDK in use) and send as a histogram/event.
- **Segment** by route template (`/product/{id}`), device type (`mobile`/`desktop`/`tablet`), connection type and country — all with limited values. Never the full URL.

## 3. Frontend errors

- Capture: JS errors (`error`), **unhandled promise rejections** (`unhandledrejection`), failure to load resources (script, CSS, image), fetch/XHR with an error or timeout.
- **Source maps** sent to the error backend **privately** (uploaded in the build, not published on the site) — without them, the stack trace is unreadable.
- **Group** equal errors (same normalized message + same frame) and count affected users.
- **Ignore known noise:** errors from browser extensions (`chrome-extension://`), bots, `ResizeObserver loop limit exceeded`, `Script error.` without details (cross-origin without CORS), very old browsers.
- Release/version as an attribute to compare deploys.

## 4. Trace from frontend to backend

- Propagate `traceparent` in fetch/XHR **only to your own APIs** (list of allowed origins in the instrumentation config). **Never to third parties** — it leaks IDs and may break their CORS.
- Allow the `traceparent` header (and `tracestate`, `baggage` if used) in the **CORS** of your APIs (`Access-Control-Allow-Headers`).
- Useful spans: document load, navigation between routes (SPA), relevant user interactions (click on "buy") and the API calls.
- The backend continues the trace from the browser's `traceparent` — but remember the trust boundary (`tracing.md`): for public APIs, you may prefer a new trace with a link.

## 5. Mobile

| Signal | Note |
|---|---|
| **Crash-free sessions / users** | main stability SLI; per app version |
| **ANR** (Android) | app frozen, not responding for seconds |
| **Startup time** | cold (new process) and warm |
| **Dropped / frozen frames** | smoothness of the interface |
| **Network requests** | latency and errors as seen by the app (mobile network included) |
| **Offline buffer** | store events without a network and send them in batches later, with a size limit |
| **App and OS version** | limited attributes; essential for health per release |
| **Symbolication** | dSYM (iOS) and the ProGuard/R8 mapping (Android) uploaded in the build — without them, crashes are unreadable |

Code: `languages/swift-ios.md` and `languages/kotlin-android.md`.

## 6. Sessions, users and privacy

- **Session ID** on spans and events, **never on a metric**.
- **Anonymous IDs** (generated on the client) by default; the user's real ID only if necessary and allowed.
- **Consent (LGPD/GDPR) before starting RUM** when collection involves personal data or persistent identifiers — respect the site's consent banner/manager.
- **Session replay:** only with explicit opt-in, with **all inputs and text masked by default**, and an LGPD/GDPR notice (screen recording can capture personal and sensitive data). This skill has no replay implementation guide.
- A URL with a query string may contain tokens and e-mails: redact it before sending.

## 7. Frontend SLIs

- Core Web Vitals at **p75 within the "good" threshold** per critical route (e.g. "75% of `/checkout` loads with LCP ≤ 2.5 s").
- **Crash-free session rate** (mobile) ≥ target per version.
- **Success of API calls from the client's point of view** (includes network failures the server never saw).

How to turn it into an SLO: `slo.md`.

## 8. Synthetic vs RUM

| | Synthetic | RUM |
|---|---|---|
| What it is | robots running scripts from several regions | real users |
| Good for | availability seen from outside, critical journeys, low traffic, detecting before users do | real experience, diversity of devices and networks |
| Limitation | only the scripted paths, controlled environment | needs volume and consent; noise |

Use both; exclude synthetic traffic from the real-user SLIs (mark it with an attribute).

## 9. Tools

- **OTel:** browser SDK (`@opentelemetry/sdk-trace-web` and the fetch/XHR/document load instrumentations), OTel Android and OTel Swift. Browser support is still maturing (logs and metrics less mature than traces).
- **RUM vendors/projects:** Grafana Faro, Sentry, Datadog RUM, New Relic Browser, Firebase Crashlytics, Embrace, among others.
- **Ingestion endpoint:** if you use the Collector, an OTLP/HTTP receiver **dedicated to the public**, with CORS restricted to your domains, a rate limit and write-only authentication — never the same internal endpoint.
- **Respect the SDK the project already uses.**
- **Default for a new web project without a tool:** OTel web for traces + `web-vitals` for Core Web Vitals, sending to the Collector. Suggest Grafana Faro or Sentry as an alternative when the user wants session replay or ready-made error grouping.

Code: `languages/javascript-browser.md`.

## 10. Cost

- **Sampling per session:** the decision applies to the whole session (keep everything or nothing), otherwise you end up with pieces of journeys.
- Send in **batches** (and `sendBeacon`/`fetch keepalive` when leaving the page) with a sending limit per session.
- Higher sampling rate for errors than for successes.

## 11. Dashboards

By **release/version**, by **route**, by **device type** and connection; Core Web Vitals p75 with the "good" threshold line; new errors per release; crash-free per version (mobile).

## 12. Anti-patterns

Details in `anti-patterns.md`: `FE-01` (averaged Web Vitals), `FE-02` (errors without source maps), `FE-03` (session replay without masking), `FE-04` (read key in the client), `TRC-07` (`traceparent` sent to third parties), `LOG-03` (URL with query or PII as an attribute).
