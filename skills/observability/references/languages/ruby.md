# Ruby

Frameworks foco: Rails, Sidekiq.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra opentelemetry.io/docs/languages/ruby.
- **Versões:** traces estáveis (`opentelemetry-sdk` 1.x); **métricas e logs em Ruby ainda são experimentais/em desenvolvimento** — confira o status antes de usar em produção. Confira versões no RubyGems.
- **Docs:** https://opentelemetry.io/docs/languages/ruby/ · https://github.com/open-telemetry/opentelemetry-ruby-contrib

## 1. Detectar

- **Manifestos:** `Gemfile`, `Gemfile.lock`.
- **Instrumentação existente:** `opentelemetry-*`, `prometheus-client`, `yabeda-*`, `ddtrace`/`datadog`, `newrelic_rpm`, `sentry-ruby`, `elastic-apm`, `lograge`, `semantic_logger`.
- **Entradas:** `config/routes.rb`, controllers, `Sidekiq::Job`/`include Sidekiq::Worker`, `ActiveJob`, consumers (`karafka`, `bunny`, `shoryuken`), `whenever`/`sidekiq-cron`, Rake tasks.
- **Saídas:** `Net::HTTP`, `Faraday`, `HTTParty`, `excon`; ActiveRecord (`pg`, `mysql2`), `redis`; producers; `aws-sdk-*`; `ruby-openai`.

## 2. Setup

```ruby
# Gemfile
gem "opentelemetry-sdk"
gem "opentelemetry-exporter-otlp"
gem "opentelemetry-instrumentation-all"

# config/initializers/opentelemetry.rb
require "opentelemetry/sdk"
require "opentelemetry/exporter/otlp"
require "opentelemetry/instrumentation/all"

OpenTelemetry::SDK.configure do |c|
  c.use_all  # todas as instrumentações das gems presentes; passe opções por gem se precisar
end
```

Variáveis: `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_TRACES_SAMPLER(_ARG)`.

## 3. Resource attributes

Por variável de ambiente; ou `c.service_name`, `c.service_version` e `c.resource = OpenTelemetry::SDK::Resources::Resource.create(...)`.

## 4. Auto-instrumentação

| Tipo | Gem `opentelemetry-instrumentation-*` | Observação |
|---|---|---|
| Servidor | `rails`, `action_pack`, `rack`, `sinatra` | `http.route` do Rails |
| Cliente HTTP | `net_http`, `faraday`, `http`, `excon` | propaga para todo destino |
| Banco/cache | `active_record`, `pg`, `mysql2`, `redis` | |
| Jobs/filas | `sidekiq`, `active_job`, `bunny`, `ruby_kafka`/`rdkafka`, `aws_sdk` | Sidekiq propaga pelo payload do job |

## 5. Métricas

O SDK de métricas OTel em Ruby (`opentelemetry-metrics-sdk`) existe mas não é estável. Em produção, avalie:

- **manter** `prometheus-client`/`yabeda` se o projeto já usa (padrão do projeto);
- **ou** métricas derivadas de spans (`spanmetrics` no Collector) para RED.

Se usar o SDK OTel de métricas, confira a API da versão; o modelo é o mesmo (counter, histogram com unidade `s` e buckets da semconv, gauge observável).

## 6. Traces

```ruby
TRACER = OpenTelemetry.tracer_provider.tracer("checkout")

def authorize(order)
  TRACER.in_span("checkout.payment.authorize", attributes: { "order.id" => order.id }) do |span|
    gateway.authorize(order)
  rescue GatewayTimeout => e
    span.record_exception(e)
    span.status = OpenTelemetry::Trace::Status.error("gateway timeout")
    raise
  end
end
```

**Propagação manual:**

```ruby
headers = {}
OpenTelemetry.propagation.inject(headers)                  # producer
ctx = OpenTelemetry.propagation.extract(message.headers)   # consumer
link = OpenTelemetry::Trace::Link.new(OpenTelemetry::Trace.current_span(ctx).context)
TRACER.in_span("process orders", kind: :consumer, links: [link]) { handle(message) }
```

**Contexto:** fiber/thread-local. Threads novas não herdam — capture `OpenTelemetry::Context.current` e use `OpenTelemetry::Context.with_current(ctx) { … }` na thread.

## 7. Logs

- JSON com `lograge` (requests) ou `semantic_logger`; injete o trace atual:

```ruby
span_ctx = OpenTelemetry::Trace.current_span.context
Rails.logger.error({ msg: "payment failed", "order.id" => order.id, "error.type" => "timeout",
                     trace_id: span_ctx.hex_trace_id, span_id: span_ctx.hex_span_id }.to_json)
```

- Padrão: stdout + `filelog`.

## 8. Erros

- Rails: `rescue_from` em `ApplicationController` (loga uma vez, registra no span, responde); a instrumentação marca 5xx.
- `error.type` = `e.class.name`.
- Sidekiq: middleware de erro / `error_handlers`; registre e deixe o retry do Sidekiq agir (span por tentativa).

## 9. Convivência

`ddtrace`/`newrelic_rpm` instrumentando as mesmas gems: não ative os dois. `yabeda`/`prometheus-client`: mantenha.

## 10. Desligar com segurança

`at_exit { OpenTelemetry.tracer_provider.shutdown }`; Rake tasks e scripts: `force_flush` no fim.

## 11. Testes

```ruby
EXPORTER = OpenTelemetry::SDK::Trace::Export::InMemorySpanExporter.new
OpenTelemetry::SDK.configure do |c|
  c.add_span_processor(OpenTelemetry::SDK::Trace::Export::SimpleSpanProcessor.new(EXPORTER))
end
# …
expect(EXPORTER.finished_spans.first.name).to eq("checkout.payment.authorize")
```

## 12. Armadilhas

- **Puma em modo cluster / Unicorn (fork):** configure o SDK **depois** do fork, em `on_worker_boot` (Puma) / `after_fork` (Unicorn); senão o processor de exportação morre no fork.
- **Sidekiq:** inicialize no processo do Sidekiq também (initializer do Rails roda lá; scripts standalone não).
- `use_all` instrumenta muita coisa: desligue o ruidoso por gem.

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

```bash
OTEL_TRACES_EXPORTER=console bin/rails server
# ou com a stack local e Grafana
```
