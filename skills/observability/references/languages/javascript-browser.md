# JavaScript no navegador

Aplicações foco: SPAs (React, Vue, Angular, Svelte) e Next.js/Nuxt no cliente. Regras gerais (privacidade, Core Web Vitals, CORS, custo): `frontend-mobile.md`.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra opentelemetry.io/docs/languages/js (browser) e a documentação da biblioteca `web-vitals`.
- **Versões:** `@opentelemetry/sdk-trace-web` e instrumentações web 0.x/2.x — o suporte de navegador ainda amadurece (traces mais maduros que métricas e logs) e a API do provider mudou entre majors (`spanProcessors` no construtor vs `addSpanProcessor`). `web-vitals` 4.x/5.x. Confira no npm.
- **Docs:** https://opentelemetry.io/docs/languages/js/getting-started/browser/ · https://github.com/GoogleChrome/web-vitals

## 1. Detectar

- **Manifestos:** `package.json` com `react`, `vue`, `@angular/core`, `svelte`, `next`, `nuxt`, `vite`.
- **Instrumentação existente:** `@opentelemetry/sdk-trace-web`, `@grafana/faro-*`, `@sentry/browser`/`@sentry/react`, `@datadog/browser-rum`, `newrelic` browser agent, `web-vitals`, Google Analytics.
- **Entradas:** rotas do router (`react-router` `<Route path>`, `vue-router`, `app/` do Next.js) — use o **template** da rota.
- **Saídas:** `fetch`, `XMLHttpRequest`, `axios`, clientes GraphQL.

## 2. Setup

```ts
// telemetry.ts — carregue o mais cedo possível no bundle
import { WebTracerProvider, BatchSpanProcessor } from '@opentelemetry/sdk-trace-web';
import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-http';
import { ZoneContextManager } from '@opentelemetry/context-zone';
import { registerInstrumentations } from '@opentelemetry/instrumentation';
import { DocumentLoadInstrumentation } from '@opentelemetry/instrumentation-document-load';
import { FetchInstrumentation } from '@opentelemetry/instrumentation-fetch';
import { UserInteractionInstrumentation } from '@opentelemetry/instrumentation-user-interaction';
import { resourceFromAttributes } from '@opentelemetry/resources';   // versões antigas: new Resource({...})

const OWN_APIS = [/^https:\/\/api\.example\.com\//];   // propagar SÓ para as próprias APIs

const provider = new WebTracerProvider({
  resource: resourceFromAttributes({
    'service.name': 'checkout-web',
    'service.version': import.meta.env.VITE_APP_VERSION,
    'deployment.environment.name': import.meta.env.MODE,
  }),
  spanProcessors: [new BatchSpanProcessor(new OTLPTraceExporter({
    url: 'https://otel-rum.example.com/v1/traces',      // endpoint público dedicado, só escrita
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

Não há variáveis de ambiente no navegador: configure no build (`import.meta.env`, `process.env.NEXT_PUBLIC_*`).

## 3. Resource attributes

`service.name` próprio do frontend (ex.: `checkout-web`), `service.version` do build (para source maps e comparação de releases), `deployment.environment.name`. Atributos do dispositivo (`browser.*`, tipo de dispositivo) limitados.

## 4. Auto-instrumentação

| Tipo | Pacote | Observação |
|---|---|---|
| Carga do documento | `instrumentation-document-load` | timings de navegação e recursos |
| fetch / XHR | `instrumentation-fetch`, `instrumentation-xml-http-request` | **`propagateTraceHeaderCorsUrls`** só com as próprias APIs |
| Interações | `instrumentation-user-interaction` | limite os eventos; um span por clique pode ser muito |
| Navegação SPA | depende do router — crie span por troca de rota com o template | |

## 5. Métricas (Core Web Vitals)

```ts
import { onLCP, onINP, onCLS, onTTFB, onFCP, type Metric } from 'web-vitals';

const route = () => currentRouteTemplate();          // '/produto/{id}', nunca location.pathname
const device = () => (matchMedia('(max-width: 768px)').matches ? 'mobile' : 'desktop');

function report(metric: Metric) {
  queue.push({
    name: `web_vital.${metric.name.toLowerCase()}`,   // lcp, inp, cls, ttfb, fcp
    value: metric.name === 'CLS' ? metric.value : metric.value / 1000,   // segundos, exceto CLS
    attributes: { 'http.route': route(), 'device.type': device(), 'web_vital.rating': metric.rating },
  });
}
[onLCP, onINP, onCLS, onTTFB, onFCP].forEach((fn) => fn(report));

addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') navigator.sendBeacon('/rum', JSON.stringify(queue.splice(0)));
});
```

Envie para um endpoint próprio (que converte em histograma) ou use `@opentelemetry/sdk-metrics` com exporter OTLP/HTTP no navegador (confira a maturidade). O SLI usa **p75** (`frontend-mobile.md`).

## 6. Traces

```ts
import { trace, SpanStatusCode } from '@opentelemetry/api';
const tracer = trace.getTracer('checkout-web');

async function onBuyClick(cart: Cart) {
  await tracer.startActiveSpan('checkout.buy', async (span) => {
    span.setAttribute('checkout.cart.items_count', cart.items.length);
    try {
      await api.createOrder(cart);            // fetch instrumentado: traceparent vai junto (domínio próprio)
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

**Contexto assíncrono:** o navegador não tem `AsyncLocalStorage`; o `ZoneContextManager` (zone.js) propaga por promises e callbacks. Sem ele, passe o contexto explicitamente (`context.with`).

**CORS:** a API precisa responder `Access-Control-Allow-Headers: traceparent, tracestate` (e `baggage` se usar).

## 7. Logs e erros

```ts
addEventListener('error', (e) => reportError(e.error ?? e.message, 'error'));
addEventListener('unhandledrejection', (e) => reportError(e.reason, 'unhandledrejection'));
```

- React: Error Boundary que registra no span ativo e envia o erro.
- Ignore ruído: `chrome-extension://`, `moz-extension://`, `ResizeObserver loop`, `Script error.` sem detalhes.
- `error.type` = nome da classe (`TypeError`) — nunca a mensagem.
- **Source maps**: gere no build e envie ao backend de erros de forma privada (não publique `.map` no site).

## 8. Erros de rede

Fetch com `!response.ok` não é exceção: registre o status no span (`http.response.status_code`) e conte como erro do lado cliente (4xx e 5xx). Falha de rede (`TypeError: Failed to fetch`) → `error.type="network"`.

## 9. Convivência

Faro, Sentry e Datadog RUM têm SDKs próprios (alguns baseados em OTel). Se o projeto já usa um, mantenha; não carregue dois SDKs instrumentando `fetch` (spans e headers duplicados).

## 10. Encerramento da página

Use `sendBeacon`/`fetch(…, { keepalive: true })` em `visibilitychange` → `hidden` (e `pagehide`). `unload` não é confiável.

## 11. Testes

Testes de unidade com `InMemorySpanExporter` (de `@opentelemetry/sdk-trace-base`) no ambiente jsdom; teste de ponta a ponta (Playwright) verificando que a requisição para a API leva `traceparent` e a de terceiros não.

## 12. Armadilhas

- `propagateTraceHeaderCorsUrls` amplo demais (ex.: `/.*/`) → `traceparent` para terceiros e erros de CORS neles.
- `location.pathname` como atributo → cardinalidade e PII.
- Chave de ingestão com permissão de leitura no bundle.
- Amostragem por evento em vez de por sessão.
- **Next.js:** código de cliente usa `instrumentation-client.ts` (versões recentes) e o servidor usa `instrumentation.ts` — confira a versão do framework.

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

Rode o app apontando o exporter para o Collector local (receiver OTLP/HTTP com CORS liberado para `http://localhost:*`), clique na jornada e confira no Grafana o trace atravessando do navegador ao backend.
