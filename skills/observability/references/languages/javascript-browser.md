# JavaScript in the browser

Focus applications: SPAs (React, Vue, Angular, Svelte) and Next.js/Nuxt on the client. General rules (privacy, Core Web Vitals, CORS, cost): `frontend-mobile.md`.

## 0. Header

- **Checked in:** 2026-11, against opentelemetry.io/docs/languages/js (browser) and the `web-vitals` library documentation.
- **Versions:** `@opentelemetry/sdk-trace-web` and web instrumentations 0.x/2.x — browser support is still maturing (traces more mature than metrics and logs) and the provider API changed between majors (`spanProcessors` in the constructor vs `addSpanProcessor`). `web-vitals` 4.x/5.x. Check on npm.
- **Docs:** https://opentelemetry.io/docs/languages/js/getting-started/browser/ · https://github.com/GoogleChrome/web-vitals

## 1. Detect

- **Manifests:** `package.json` with `react`, `vue`, `@angular/core`, `svelte`, `next`, `nuxt`, `vite`.
- **Existing instrumentation:** `@opentelemetry/sdk-trace-web`, `@grafana/faro-*`, `@sentry/browser`/`@sentry/react`, `@datadog/browser-rum`, `newrelic` browser agent, `web-vitals`, Google Analytics.
- **Entries:** router routes (`react-router` `<Route path>`, `vue-router`, Next.js `app/`) — use the route **template**.
- **Exits:** `fetch`, `XMLHttpRequest`, `axios`, GraphQL clients.

## 2. Setup

```ts
// telemetry.ts — load as early as possible in the bundle
import { WebTracerProvider, BatchSpanProcessor } from '@opentelemetry/sdk-trace-web';
import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-http';
import { ZoneContextManager } from '@opentelemetry/context-zone';
import { registerInstrumentations } from '@opentelemetry/instrumentation';
import { DocumentLoadInstrumentation } from '@opentelemetry/instrumentation-document-load';
import { FetchInstrumentation } from '@opentelemetry/instrumentation-fetch';
import { UserInteractionInstrumentation } from '@opentelemetry/instrumentation-user-interaction';
import { resourceFromAttributes } from '@opentelemetry/resources';   // older versions: new Resource({...})

const OWN_APIS = [/^https:\/\/api\.example\.com\//];   // propagate ONLY to your own APIs

const provider = new WebTracerProvider({
  resource: resourceFromAttributes({
    'service.name': 'checkout-web',
    'service.version': import.meta.env.VITE_APP_VERSION,
    'deployment.environment.name': import.meta.env.MODE,
  }),
  spanProcessors: [new BatchSpanProcessor(new OTLPTraceExporter({
    url: 'https://otel-rum.example.com/v1/traces',      // dedicated public endpoint, write-only
  }))],
});
provider.register({ contextManager: new ZoneContextManager() });

registerInstrumentations({
  instrumentations: [
    new DocumentLoadInstrumentation(),
    new FetchInstrumentation({ propagateTraceHeaderCorsUrls: OWN_APIS, clearTimingResources: true }),
    new UserInteractionInstrumentation({ eventNames: ['click', 'submit'] }),
  ],
});
```

There are no environment variables in the browser: configure at build time (`import.meta.env`, `process.env.NEXT_PUBLIC_*`).

## 3. Resource attributes

The frontend's own `service.name` (e.g. `checkout-web`), `service.version` from the build (for source maps and release comparison), `deployment.environment.name`. Limited device attributes (`browser.*`, device type).

## 4. Auto-instrumentation

| Type | Package | Note |
|---|---|---|
| Document load | `instrumentation-document-load` | navigation and resource timings |
| fetch / XHR | `instrumentation-fetch`, `instrumentation-xml-http-request` | **`propagateTraceHeaderCorsUrls`** only with your own APIs |
| Interactions | `instrumentation-user-interaction` | limit the events; one span per click may be too much |
| SPA navigation | depends on the router — create a span per route change with the template | |

## 5. Metrics (Core Web Vitals)

```ts
import { onLCP, onINP, onCLS, onTTFB, onFCP, type Metric } from 'web-vitals';

const route = () => currentRouteTemplate();          // '/product/{id}', never location.pathname
const device = () => (matchMedia('(max-width: 768px)').matches ? 'mobile' : 'desktop');

function report(metric: Metric) {
  queue.push({
    name: `web_vital.${metric.name.toLowerCase()}`,   // lcp, inp, cls, ttfb, fcp
    value: metric.name === 'CLS' ? metric.value : metric.value / 1000,   // seconds, except CLS
    attributes: { 'http.route': route(), 'device.type': device(), 'web_vital.rating': metric.rating },
  });
}
[onLCP, onINP, onCLS, onTTFB, onFCP].forEach((fn) => fn(report));

addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') navigator.sendBeacon('/rum', JSON.stringify(queue.splice(0)));
});
```

Send to your own endpoint (which converts to a histogram) or use `@opentelemetry/sdk-metrics` with the OTLP/HTTP exporter in the browser (check its maturity). The SLI uses **p75** (`frontend-mobile.md`).

## 6. Traces

```ts
import { trace, SpanStatusCode } from '@opentelemetry/api';
const tracer = trace.getTracer('checkout-web');

async function onBuyClick(cart: Cart) {
  await tracer.startActiveSpan('checkout.buy', async (span) => {
    span.setAttribute('checkout.cart.items_count', cart.items.length);
    try {
      await api.createOrder(cart);            // instrumented fetch: traceparent goes along (own domain)
    } catch (e) {
      span.recordException(e as Error);
      span.setStatus({ code: SpanStatusCode.ERROR });
      throw e;
    } finally {
      span.end();
    }
  });
}
```

**Async context:** the browser has no `AsyncLocalStorage`; `ZoneContextManager` (zone.js) propagates through promises and callbacks. Without it, pass the context explicitly (`context.with`).

**CORS:** the API has to respond with `Access-Control-Allow-Headers: traceparent, tracestate` (and `baggage` if used).

## 7. Logs and errors

```ts
addEventListener('error', (e) => reportError(e.error ?? e.message, 'error'));
addEventListener('unhandledrejection', (e) => reportError(e.reason, 'unhandledrejection'));
```

- React: an Error Boundary that records on the active span and sends the error.
- Ignore noise: `chrome-extension://`, `moz-extension://`, `ResizeObserver loop`, `Script error.` without details.
- `error.type` = class name (`TypeError`) — never the message.
- **Source maps**: generate them in the build and send them to the error backend privately (do not publish `.map` on the site).

## 8. Network errors

A fetch with `!response.ok` is not an exception: record the status on the span (`http.response.status_code`) and count it as a client-side error (4xx and 5xx). Network failure (`TypeError: Failed to fetch`) → `error.type="network"`.

## 9. Coexistence

Faro, Sentry and Datadog RUM have their own SDKs (some based on OTel). If the project already uses one, keep it; do not load two SDKs instrumenting `fetch` (duplicated spans and headers).

## 10. Page teardown

Use `sendBeacon`/`fetch(…, { keepalive: true })` on `visibilitychange` → `hidden` (and `pagehide`). `unload` is not reliable.

## 11. Tests

Unit tests with `InMemorySpanExporter` (from `@opentelemetry/sdk-trace-base`) in the jsdom environment; end-to-end test (Playwright) checking that the request to the API carries `traceparent` and the one to third parties does not.

## 12. Pitfalls

- `propagateTraceHeaderCorsUrls` too broad (e.g. `/.*/`) → `traceparent` to third parties and CORS errors there.
- `location.pathname` as an attribute → cardinality and PII.
- Ingestion key with read permission in the bundle.
- Sampling per event instead of per session.
- **Next.js:** client code uses `instrumentation-client.ts` (recent versions) and the server uses `instrumentation.ts` — check the framework version.

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

Run the app with the exporter pointing to the local Collector (OTLP/HTTP receiver with CORS allowed for `http://localhost:*`), click through the journey and check in Grafana that the trace crosses from the browser to the backend.
