# Node.js e TypeScript

Frameworks foco: Express, Fastify, NestJS.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra opentelemetry.io/docs/languages/js.
- **Versões:** `@opentelemetry/api` 1.x; `@opentelemetry/sdk-node` e `@opentelemetry/auto-instrumentations-node` 0.x (mudam com frequência — algumas opções do `NodeSDK` foram renomeadas entre versões). Confira no npm antes de fixar.
- **Docs:** https://opentelemetry.io/docs/languages/js/getting-started/nodejs/ · https://opentelemetry.io/docs/zero-code/js/

## 1. Detectar

- **Manifestos:** `package.json` (+ `"type": "module"` indica ESM), `tsconfig.json` (`module`), lockfile.
- **Instrumentação existente:** `@opentelemetry/*`, `prom-client`, `dd-trace`, `newrelic`, `@sentry/node`, `elastic-apm-node`, `@vercel/otel`. Procure `--require`/`--import` em scripts e `NODE_OPTIONS`.
- **Entradas:** `app.get/post` e `Router` (Express), `fastify.route`/`fastify.get`, `@Controller`/`@Get` (NestJS), `kafkajs` `consumer.run`, `amqplib` `consume`, BullMQ `Worker`, `node-cron`, `@Cron` (NestJS).
- **Saídas:** `fetch` (undici), `axios`, `got`, `http.request`; `pg`, `mysql2`, `prisma`, `typeorm`, `mongodb`, `ioredis`/`redis`; producers; `@aws-sdk/*`; `openai`, `@anthropic-ai/sdk`.

## 2. Setup

**O SDK precisa iniciar antes de qualquer `import` da aplicação** — a instrumentação funciona interceptando o carregamento dos módulos.

**Sem mudar código (CommonJS):**

```bash
npm i @opentelemetry/api @opentelemetry/auto-instrumentations-node
export OTEL_SERVICE_NAME=checkout OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
export OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=production,service.version=1.42.0
export OTEL_NODE_DISABLED_INSTRUMENTATIONS=fs,dns,net      # ruído
node --require @opentelemetry/auto-instrumentations-node/register app.js
```

**No código (recomendado para controle; funciona em ESM e CJS):**

```ts
// instrumentation.mjs (ou .ts compilado)
import { register } from 'node:module';
register('@opentelemetry/instrumentation/hook.mjs', import.meta.url);   // necessário para ESM (Node 20.6+)

import { NodeSDK } from '@opentelemetry/sdk-node';
import { getNodeAutoInstrumentations } from '@opentelemetry/auto-instrumentations-node';
import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-proto';
import { OTLPMetricExporter } from '@opentelemetry/exporter-metrics-otlp-proto';
import { PeriodicExportingMetricReader } from '@opentelemetry/sdk-metrics';

const sdk = new NodeSDK({
  traceExporter: new OTLPTraceExporter(),
  metricReader: new PeriodicExportingMetricReader({ exporter: new OTLPMetricExporter() }),  // em versões recentes: metricReaders: [...]
  instrumentations: [getNodeAutoInstrumentations({
    '@opentelemetry/instrumentation-fs': { enabled: false },
  })],
});
sdk.start();

process.on('SIGTERM', () => { sdk.shutdown().finally(() => process.exit(0)); });
```

```bash
node --import ./instrumentation.mjs app.mjs
# TypeScript em dev: npx tsx --import ./instrumentation.ts src/app.ts
```

Não combine `--import ./instrumentation.mjs` com `--require …/register` em `NODE_OPTIONS` (instrumentação dupla).

## 3. Resource attributes

`OTEL_SERVICE_NAME` e `OTEL_RESOURCE_ATTRIBUTES` são lidos pelo `NodeSDK`. Detectores de host/container/cloud: `resourceDetectors` do `NodeSDK` ou `OTEL_NODE_RESOURCE_DETECTORS=env,host,os,container`.

## 4. Auto-instrumentação

| Tipo | Instrumentação | Observação |
|---|---|---|
| Servidor HTTP | `http`, `express`, `fastify`, `@nestjs/core`, `koa`, `hapi` | `http.route` vem do framework; sem instrumentação do framework, só `http` (sem rota) |
| Cliente HTTP | `http`, `undici` (fetch), | propaga para todo destino — restrinja (seção 6) |
| Banco/cache | `pg`, `mysql2`, `mongodb`, `ioredis`, `redis`; Prisma tem instrumentação própria | |
| Fila | `kafkajs`, `amqplib`, `aws-sdk` (SQS); BullMQ via pacote da comunidade | confira a propagação |
| gRPC | `grpc-js` | |
| Logs | `pino`, `winston`, `bunyan` | injetam `trace_id`/`span_id` e podem enviar via OTLP |
| LLM | pacotes de instrumentação GenAI (oficiais ou da comunidade) | captura de conteúdo desligada por padrão |

## 5. Métricas

```ts
import { metrics } from '@opentelemetry/api';

const meter = metrics.getMeter('checkout');
const SECONDS = [0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10];

const paymentDuration = meter.createHistogram('checkout.payment.duration', {
  unit: 's', description: 'Tempo para autorizar o pagamento',
  advice: { explicitBucketBoundaries: SECONDS },
});
const ordersCreated = meter.createCounter('checkout.orders.created', { unit: '{order}' });
meter.createObservableGauge('checkout.pool.connections.used', { unit: '{connection}' })
  .addCallback((r) => r.observe(pool.totalCount - pool.idleCount));

ordersCreated.add(1, { 'checkout.payment.method': 'pix' });
```

**Views:** opção `views` do `NodeSDK`/`MeterProvider` (`{ instrumentName, aggregation, attributeKeys }` — a forma exata mudou entre versões do `sdk-metrics`; confira). **Temporality:** `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE`.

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

**Propagação manual (fila):**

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

**Contexto assíncrono:** `AsyncLocalStorage` (usado pelo SDK) atravessa `await`, promises e timers. Quebra com: callbacks de bibliotecas que usam pools próprios, event emitters criados fora do contexto e alguns drivers — use `context.bind(fn)` ou `context.with(ctx, fn)`.

**Restringir propagação a domínios internos:** a instrumentação `http`/`undici` injeta em toda saída. Use hooks de requisição para pular hosts externos (`ignoreOutgoingRequestHook` evita o span inteiro) ou um propagator customizado que só injeta para hosts permitidos.

## 7. Logs

`pino` com JSON nativo; a instrumentação `pino` adiciona `trace_id`, `span_id`, `trace_flags`:

```ts
import pino from 'pino';
const log = pino({ level: process.env.LOG_LEVEL ?? 'info', messageKey: 'msg' });
log.error({ 'order.id': order.id, 'error.type': 'timeout' }, 'payment failed');
```

Padrão em projeto novo: stdout + `filelog`. Envio por OTLP: opção `disableLogSending` da instrumentação controla (confira a versão).

## 8. Erros

- **Express:** middleware de erro `(err, req, res, next)` no fim — registra no span ativo, loga uma vez, responde.
- **Fastify:** `setErrorHandler`; **NestJS:** `ExceptionFilter` global.
- `error.type`: `err.constructor.name` (classes próprias com nomes estáveis) ou `err.code` (`ECONNRESET`, `ETIMEDOUT`) normalizado; nunca `err.message`.
- Global: `process.on('uncaughtException')` e `process.on('unhandledRejection')` — registra, loga, `await sdk.shutdown()`, sai.

## 9. Convivência com o que já existe

- `prom-client`: mantenha; não duplique as métricas HTTP.
- `dd-trace`/`newrelic`: não carregue junto com o SDK OTel instrumentando as mesmas libs.
- `@sentry/node` recente usa OTel internamente: configure para compartilhar o mesmo `TracerProvider` em vez de dois SDKs (confira a documentação do Sentry).
- **Next.js:** use o `instrumentation.ts` do framework (`register()`), com `@vercel/otel` ou `NodeSDK` no runtime Node.

## 10. Desligar com segurança

`sdk.shutdown()` em `SIGTERM`/`SIGINT` e antes de `process.exit()` em scripts e jobs. Serverless: flush por invocação (ou layer do fornecedor).

## 11. Testes

```ts
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from '@opentelemetry/sdk-trace-base';

const exporter = new InMemorySpanExporter();
const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });  // versões antigas: provider.addSpanProcessor(...)
trace.setGlobalTracerProvider(provider);

await authorizePayment(order);
expect(exporter.getFinishedSpans()[0].name).toBe('checkout.payment.authorize');
```

Métricas: `MeterProvider` com `PeriodicExportingMetricReader` + `InMemoryMetricExporter` e `forceFlush()`.

## 12. Armadilhas

- **SDK iniciado depois dos imports** → nada é instrumentado. Use `--import`/`--require`.
- **ESM** sem o hook de loader (`register(...)`) → bibliotecas ESM não são instrumentadas.
- **Bundlers** (esbuild, webpack, ncc) embutem os módulos e quebram a interceptação: marque os pacotes instrumentados como `external` ou use a instrumentação suportada pelo bundler.
- `instrumentation-fs` e `dns` geram muitos spans inúteis: desligue.
- Vários workers (`cluster`, PM2): o SDK roda por processo — inicialize em cada worker.

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

```bash
OTEL_TRACES_EXPORTER=console OTEL_METRICS_EXPORTER=console node --import ./instrumentation.mjs app.mjs
# ou com a stack local (docker-compose.observability.yaml) e Grafana em http://localhost:3000
```
