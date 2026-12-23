# Node.js and TypeScript

Focus frameworks: Express, Fastify, NestJS.

## 0. Header

- **Checked in:** 2026-11, against opentelemetry.io/docs/languages/js.
- **Versions:** `@opentelemetry/api` 1.x; `@opentelemetry/sdk-node` and `@opentelemetry/auto-instrumentations-node` 0.x (they change often — some `NodeSDK` options were renamed between versions). Check on npm before pinning.
- **Docs:** https://opentelemetry.io/docs/languages/js/getting-started/nodejs/ · https://opentelemetry.io/docs/zero-code/js/

## 1. Detect

- **Manifests:** `package.json` (+ `"type": "module"` indicates ESM), `tsconfig.json` (`module`), lockfile.
- **Existing instrumentation:** `@opentelemetry/*`, `prom-client`, `dd-trace`, `newrelic`, `@sentry/node`, `elastic-apm-node`, `@vercel/otel`. Look for `--require`/`--import` in scripts and `NODE_OPTIONS`.
- **Entries:** `app.get/post` and `Router` (Express), `fastify.route`/`fastify.get`, `@Controller`/`@Get` (NestJS), `kafkajs` `consumer.run`, `amqplib` `consume`, BullMQ `Worker`, `node-cron`, `@Cron` (NestJS).
- **Exits:** `fetch` (undici), `axios`, `got`, `http.request`; `pg`, `mysql2`, `prisma`, `typeorm`, `mongodb`, `ioredis`/`redis`; producers; `@aws-sdk/*`; `openai`, `@anthropic-ai/sdk`.

## 2. Setup

**The SDK has to start before any application `import`** — the instrumentation works by intercepting module loading.

**Without changing code (CommonJS):**

```bash
npm i @opentelemetry/api @opentelemetry/auto-instrumentations-node
export OTEL_SERVICE_NAME=checkout OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
export OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=production,service.version=1.42.0
export OTEL_NODE_DISABLED_INSTRUMENTATIONS=fs,dns,net      # noise
node --require @opentelemetry/auto-instrumentations-node/register app.js
```

**In code (recommended for control; works in ESM and CJS):**

```ts
// instrumentation.mjs (or compiled .ts)
import { register } from 'node:module';
register('@opentelemetry/instrumentation/hook.mjs', import.meta.url);   // required for ESM (Node 20.6+)

import { NodeSDK } from '@opentelemetry/sdk-node';
import { getNodeAutoInstrumentations } from '@opentelemetry/auto-instrumentations-node';
import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-proto';
import { OTLPMetricExporter } from '@opentelemetry/exporter-metrics-otlp-proto';
import { PeriodicExportingMetricReader } from '@opentelemetry/sdk-metrics';

const sdk = new NodeSDK({
  traceExporter: new OTLPTraceExporter(),
  metricReader: new PeriodicExportingMetricReader({ exporter: new OTLPMetricExporter() }),  // in recent versions: metricReaders: [...]
  instrumentations: [getNodeAutoInstrumentations({
    '@opentelemetry/instrumentation-fs': { enabled: false },
  })],
});
sdk.start();

process.on('SIGTERM', () => { sdk.shutdown().finally(() => process.exit(0)); });
```

```bash
node --import ./instrumentation.mjs app.mjs
# TypeScript in dev: npx tsx --import ./instrumentation.ts src/app.ts
```

Do not combine `--import ./instrumentation.mjs` with `--require …/register` in `NODE_OPTIONS` (double instrumentation).

## 3. Resource attributes

`OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES` are read by `NodeSDK`. Host/container/cloud detectors: `resourceDetectors` in `NodeSDK` or `OTEL_NODE_RESOURCE_DETECTORS=env,host,os,container`.

## 4. Auto-instrumentation

| Type | Instrumentation | Note |
|---|---|---|
| HTTP server | `http`, `express`, `fastify`, `@nestjs/core`, `koa`, `hapi` | `http.route` comes from the framework; without the framework's instrumentation, only `http` (no route) |
| HTTP client | `http`, `undici` (fetch) | propagates to every destination — restrict it (section 6) |
| Database/cache | `pg`, `mysql2`, `mongodb`, `ioredis`, `redis`; Prisma has its own instrumentation | |
| Queue | `kafkajs`, `amqplib`, `aws-sdk` (SQS); BullMQ through a community package | check the propagation |
| gRPC | `grpc-js` | |
| Logs | `pino`, `winston`, `bunyan` | inject `trace_id`/`span_id` and can send through OTLP |
| LLM | GenAI instrumentation packages (official or community) | content capture off by default |

## 5. Metrics

```ts
import { metrics } from '@opentelemetry/api';

const meter = metrics.getMeter('checkout');
const SECONDS = [0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10];

const paymentDuration = meter.createHistogram('checkout.payment.duration', {
  unit: 's', description: 'Time to authorize the payment',
  advice: { explicitBucketBoundaries: SECONDS },
});
const ordersCreated = meter.createCounter('checkout.orders.created', { unit: '{order}' });
meter.createObservableGauge('checkout.pool.connections.used', { unit: '{connection}' })
  .addCallback((r) => r.observe(pool.totalCount - pool.idleCount));

ordersCreated.add(1, { 'checkout.payment.method': 'pix' });
```

**Views:** the `views` option of `NodeSDK`/`MeterProvider` (`{ instrumentName, aggregation, attributeKeys }` — the exact form changed between `sdk-metrics` versions; check). **Temporality:** `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE`.

## 6. Traces

```ts
import { trace, SpanStatusCode, SpanKind, context, propagation } from '@opentelemetry/api';

const tracer = trace.getTracer('checkout');

export async function authorizePayment(order: Order) {
  return tracer.startActiveSpan('checkout.payment.authorize', async (span) => {
    span.setAttribute('order.id', order.id);
    try {
      return await gateway.authorize(order);
    } catch (e) {
      span.recordException(e as Error);
      span.setStatus({ code: SpanStatusCode.ERROR, message: 'authorize failed' });
      throw e;
    } finally {
      span.end();
    }
  });
}
```

**Manual propagation (queue):**

```ts
// producer
await tracer.startActiveSpan('send orders', { kind: SpanKind.PRODUCER }, async (span) => {
  const headers: Record<string, string> = {};
  propagation.inject(context.active(), headers);
  await producer.send({ topic: 'orders', messages: [{ value: body, headers }] });
  span.end();
});

// consumer
const remote = propagation.extract(context.active(), toStringHeaders(message.headers));
const link = trace.getSpanContext(remote);
await tracer.startActiveSpan('process orders',
  { kind: SpanKind.CONSUMER, links: link ? [{ context: link }] : [] },
  async (span) => { try { await handle(message); } finally { span.end(); } });
```

**Async context:** `AsyncLocalStorage` (used by the SDK) crosses `await`, promises and timers. It breaks with: callbacks from libraries that use their own pools, event emitters created outside the context and some drivers — use `context.bind(fn)` or `context.with(ctx, fn)`.

**Restricting propagation to internal domains:** the `http`/`undici` instrumentation injects into every exit. Use request hooks to skip external hosts (`ignoreOutgoingRequestHook` skips the whole span) or a custom propagator that only injects for allowed hosts.

## 7. Logs

`pino` with native JSON; the `pino` instrumentation adds `trace_id`, `span_id`, `trace_flags`:

```ts
import pino from 'pino';
const log = pino({ level: process.env.LOG_LEVEL ?? 'info', messageKey: 'msg' });
log.error({ 'order.id': order.id, 'error.type': 'timeout' }, 'payment failed');
```

Default for a new project: stdout + `filelog`. Sending through OTLP: controlled by the instrumentation's `disableLogSending` option (check the version).

## 8. Errors

- **Express:** error middleware `(err, req, res, next)` at the end — records on the active span, logs once, responds.
- **Fastify:** `setErrorHandler`; **NestJS:** global `ExceptionFilter`.
- `error.type`: `err.constructor.name` (custom classes with stable names) or a normalized `err.code` (`ECONNRESET`, `ETIMEDOUT`); never `err.message`.
- Global: `process.on('uncaughtException')` and `process.on('unhandledRejection')` — records, logs, `await sdk.shutdown()`, exits.

## 9. Coexisting with what is already there

- `prom-client`: keep it; do not duplicate the HTTP metrics.
- `dd-trace`/`newrelic`: do not load them together with the OTel SDK instrumenting the same libs.
- Recent `@sentry/node` uses OTel internally: configure it to share the same `TracerProvider` instead of running two SDKs (check the Sentry documentation).
- **Next.js:** use the framework's `instrumentation.ts` (`register()`), with `@vercel/otel` or `NodeSDK` in the Node runtime.

## 10. Shutting down safely

`sdk.shutdown()` on `SIGTERM`/`SIGINT` and before `process.exit()` in scripts and jobs. Serverless: flush per invocation (or the vendor's layer).

## 11. Tests

```ts
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from '@opentelemetry/sdk-trace-base';

const exporter = new InMemorySpanExporter();
const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });  // older versions: provider.addSpanProcessor(...)
trace.setGlobalTracerProvider(provider);

await authorizePayment(order);
expect(exporter.getFinishedSpans()[0].name).toBe('checkout.payment.authorize');
```

Metrics: `MeterProvider` with `PeriodicExportingMetricReader` + `InMemoryMetricExporter` and `forceFlush()`.

## 12. Pitfalls

- **SDK started after the imports** → nothing is instrumented. Use `--import`/`--require`.
- **ESM** without the loader hook (`register(...)`) → ESM libraries are not instrumented.
- **Bundlers** (esbuild, webpack, ncc) inline the modules and break the interception: mark the instrumented packages as `external` or use the instrumentation supported by the bundler.
- `instrumentation-fs` and `dns` generate many useless spans: turn them off.
- Several workers (`cluster`, PM2): the SDK runs per process — initialize it in each worker.

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

```bash
OTEL_TRACES_EXPORTER=console OTEL_METRICS_EXPORTER=console node --import ./instrumentation.mjs app.mjs
# or with the local stack (docker-compose.observability.yaml) and Grafana at http://localhost:3000
```
