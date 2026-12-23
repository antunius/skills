# PHP

Focus frameworks: Laravel, Symfony.

## 0. Header

- **Checked in:** 2026-11, against opentelemetry.io/docs/languages/php.
- **Versions:** `open-telemetry/sdk` and `open-telemetry/exporter-otlp` 1.x; `opentelemetry` PECL extension (required for auto-instrumentation, PHP 8+); `open-telemetry/opentelemetry-auto-*` packages per framework/library. Check on Packagist and PECL.
- **Docs:** https://opentelemetry.io/docs/languages/php/ · https://opentelemetry.io/docs/zero-code/php/

## 1. Detect

- **Manifests:** `composer.json`, `composer.lock`; `php.ini`/Dockerfile for extensions.
- **Existing instrumentation:** `open-telemetry/*`, `promphp/prometheus_client_php`, `datadog/dd-trace` (`ddtrace` extension), `newrelic` (extension), `sentry/sentry-laravel`.
- **Entries:** `routes/web.php`/`routes/api.php` (Laravel), `#[Route]` (Symfony), Laravel queues (`ShouldQueue`), Symfony Messenger handlers, `Kernel::schedule` / `schedule:run`, Artisan/Console commands.
- **Exits:** Guzzle / PSR-18, `Http::` (Laravel), PDO/Eloquent/Doctrine, Redis (`phpredis`, `predis`), queue producers, AWS SDK, LLM clients.

## 2. Setup

**Auto-instrumentation (extension + packages):**

```bash
pecl install opentelemetry          # and enable extension=opentelemetry in php.ini
composer require open-telemetry/sdk open-telemetry/exporter-otlp \
  open-telemetry/opentelemetry-auto-laravel open-telemetry/opentelemetry-auto-psr18 \
  open-telemetry/opentelemetry-auto-pdo
# (Symfony: open-telemetry/opentelemetry-auto-symfony)
```

```bash
OTEL_PHP_AUTOLOAD_ENABLED=true
OTEL_SERVICE_NAME=checkout
OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=production,service.version=1.42.0
OTEL_TRACES_EXPORTER=otlp
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318     # local/sidecar Collector
OTEL_PROPAGATORS=tracecontext,baggage
```

## 3. Resource attributes

Through environment variables (read by the SDK autoload).

## 4. Auto-instrumentation

| Type | `opentelemetry-auto-*` package | Note |
|---|---|---|
| Server | `laravel`, `symfony`, `slim` | the framework's route template |
| HTTP client | `psr18`, `guzzle`, `curl` (check) | propagates to every destination |
| Database | `pdo`, `doctrine` (check) | |
| Queues | Laravel queue (in the laravel package), Symfony Messenger (check) | |

## 5. Metrics

**PHP's main pitfall:** in PHP-FPM each request is a short-lived process/context. Cumulative per-process metrics reset on every request. Options:

- export with **delta temporality** (`OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta`) to a Collector that converts to cumulative (`deltatocumulative` processor) when the backend is Prometheus;
- or **metrics derived from spans** in the Collector (`spanmetrics`) for RED — often the simplest path in PHP;
- `promphp/prometheus_client_php` with shared storage (Redis/APCu) if the project already uses it.

```php
$meter = \OpenTelemetry\API\Globals::meterProvider()->getMeter('checkout');
$orders = $meter->createCounter('checkout.orders.created', '{order}');
$duration = $meter->createHistogram('checkout.payment.duration', 's', 'Time to authorize the payment',
    ['ExplicitBucketBoundaries' => [0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10]]);  // advice: check the form in your version
$orders->add(1, ['checkout.payment.method' => 'pix']);
```

## 6. Traces

```php
use OpenTelemetry\API\Globals;
use OpenTelemetry\API\Trace\StatusCode;

$tracer = Globals::tracerProvider()->getTracer('checkout');
$span = $tracer->spanBuilder('checkout.payment.authorize')->startSpan();
$scope = $span->activate();
try {
    $span->setAttribute('order.id', $order->id);
    return $this->gateway->authorize($order);
} catch (GatewayTimeoutException $e) {
    $span->recordException($e);
    $span->setStatus(StatusCode::STATUS_ERROR, 'gateway timeout');
    throw $e;
} finally {
    $scope->detach();
    $span->end();
}
```

**Manual propagation (queue):** `TraceContextPropagator::getInstance()->inject($headers)` in the producer; `->extract($headers)` in the consumer, and `->addLink(Span::fromContext($ctx)->getContext())` when creating the consumption span.

## 7. Logs

Monolog with `JsonFormatter` on stdout; a processor that adds `trace_id`/`span_id` from the current span (`Span::getCurrent()->getContext()->getTraceId()`), or OTel's Monolog handler (`open-telemetry/opentelemetry-logger-monolog`) to send through OTLP.

## 8. Errors

- Laravel: `Handler::report()`/`withExceptions` — record on the current span and log once.
- Symfony: `kernel.exception` listener.
- `error.type` = `get_class($e)`.

## 9. Coexistence

`ddtrace` or `newrelic` extension + `opentelemetry` instrumenting the same code: avoid it; choose one.

## 10. Shutting down safely

The SDK exports at the end of the request (shutdown registered by the autoload). To avoid adding latency to the response, use a **local Collector** (sidecar/host) with `http/protobuf`, and `fastcgi_finish_request()` when available. Long-running workers (Octane, RoadRunner, queues): the process lives a long time — treat it as an ordinary service, with a flush periodically and on shutdown.

## 11. Tests

`OpenTelemetry\SDK\Trace\SpanExporter\InMemoryExporter` with `SimpleSpanProcessor`; check `$exporter->getSpans()`.

## 12. Pitfalls

- Exporting straight to a remote backend on every FPM request → latency and failures; use a local Collector.
- Cumulative metrics in FPM (section 5).
- Forgetting `$scope->detach()` leaks context between spans.
- Extension not enabled in the CLI (`php -m`) → queue workers without instrumentation.

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

```bash
OTEL_TRACES_EXPORTER=console php artisan serve     # or php -S with OTEL_PHP_AUTOLOAD_ENABLED=true
```
