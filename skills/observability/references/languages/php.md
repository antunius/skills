# PHP

Frameworks foco: Laravel, Symfony.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra opentelemetry.io/docs/languages/php.
- **Versões:** `open-telemetry/sdk` e `open-telemetry/exporter-otlp` 1.x; extensão PECL `opentelemetry` (necessária para auto-instrumentação, PHP 8+); pacotes `open-telemetry/opentelemetry-auto-*` por framework/biblioteca. Confira no Packagist e PECL.
- **Docs:** https://opentelemetry.io/docs/languages/php/ · https://opentelemetry.io/docs/zero-code/php/

## 1. Detectar

- **Manifestos:** `composer.json`, `composer.lock`; `php.ini`/Dockerfile para extensões.
- **Instrumentação existente:** `open-telemetry/*`, `promphp/prometheus_client_php`, `datadog/dd-trace` (extensão `ddtrace`), `newrelic` (extensão), `sentry/sentry-laravel`.
- **Entradas:** `routes/web.php`/`routes/api.php` (Laravel), `#[Route]` (Symfony), filas Laravel (`ShouldQueue`), Symfony Messenger handlers, `Kernel::schedule` / `schedule:run`, comandos Artisan/Console.
- **Saídas:** Guzzle / PSR-18, `Http::` (Laravel), PDO/Eloquent/Doctrine, Redis (`phpredis`, `predis`), producers de fila, AWS SDK, clientes de LLM.

## 2. Setup

**Auto-instrumentação (extensão + pacotes):**

```bash
pecl install opentelemetry          # e habilite extension=opentelemetry no php.ini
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
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318     # Collector local/sidecar
OTEL_PROPAGATORS=tracecontext,baggage
```

## 3. Resource attributes

Por variável de ambiente (lidas pelo autoload do SDK).

## 4. Auto-instrumentação

| Tipo | Pacote `opentelemetry-auto-*` | Observação |
|---|---|---|
| Servidor | `laravel`, `symfony`, `slim` | rota template do framework |
| Cliente HTTP | `psr18`, `guzzle`, `curl` (confira) | propaga para todo destino |
| Banco | `pdo`, `doctrine` (confira) | |
| Filas | Laravel queue (no pacote laravel), Symfony Messenger (confira) | |

## 5. Métricas

**Armadilha principal do PHP:** em PHP-FPM cada requisição é um processo/contexto curto. Métricas cumulativas por processo zeram a cada requisição. Opções:

- exportar com **temporality delta** (`OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta`) para um Collector que converte para cumulativo (`deltatocumulative` processor) quando o backend é Prometheus;
- ou **métricas derivadas de spans** no Collector (`spanmetrics`) para RED — muitas vezes o caminho mais simples em PHP;
- `promphp/prometheus_client_php` com storage compartilhado (Redis/APCu) se o projeto já usa.

```php
$meter = \OpenTelemetry\API\Globals::meterProvider()->getMeter('checkout');
$orders = $meter->createCounter('checkout.orders.created', '{order}');
$duration = $meter->createHistogram('checkout.payment.duration', 's', 'Tempo para autorizar o pagamento',
    ['ExplicitBucketBoundaries' => [0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10]]);  // advice: confira a forma na versão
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

**Propagação manual (fila):** `TraceContextPropagator::getInstance()->inject($headers)` no producer; `->extract($headers)` no consumer, e `->addLink(Span::fromContext($ctx)->getContext())` ao criar o span de consumo.

## 7. Logs

Monolog com `JsonFormatter` no stdout; processor que adiciona `trace_id`/`span_id` do span atual (`Span::getCurrent()->getContext()->getTraceId()`), ou o handler Monolog do OTel (`open-telemetry/opentelemetry-logger-monolog`) para envio por OTLP.

## 8. Erros

- Laravel: `Handler::report()`/`withExceptions` — registre no span atual e logue uma vez.
- Symfony: listener de `kernel.exception`.
- `error.type` = `get_class($e)`.

## 9. Convivência

Extensão `ddtrace` ou `newrelic` + `opentelemetry` instrumentando o mesmo código: evite; escolha uma.

## 10. Desligar com segurança

O SDK exporta no fim da requisição (shutdown registrado pelo autoload). Para não adicionar latência à resposta, use **Collector local** (sidecar/host) com `http/protobuf`, e `fastcgi_finish_request()` quando disponível. Workers longos (Octane, RoadRunner, filas): o processo vive muito — trate como serviço comum, com flush periódico e no shutdown.

## 11. Testes

`OpenTelemetry\SDK\Trace\SpanExporter\InMemoryExporter` com `SimpleSpanProcessor`; verifique `$exporter->getSpans()`.

## 12. Armadilhas

- Exportar direto para um backend remoto em cada requisição FPM → latência e falhas; use Collector local.
- Métricas cumulativas em FPM (seção 5).
- Esquecer `$scope->detach()` vaza contexto entre spans.
- Extensão não habilitada no CLI (`php -m`) → workers de fila sem instrumentação.

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

```bash
OTEL_TRACES_EXPORTER=console php artisan serve     # ou php -S com OTEL_PHP_AUTOLOAD_ENABLED=true
```
