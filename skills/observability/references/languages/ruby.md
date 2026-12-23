# Ruby

Focus frameworks: Rails, Sidekiq.

## 0. Header

- **Checked in:** 2026-11, against opentelemetry.io/docs/languages/ruby.
- **Versions:** traces are stable (`opentelemetry-sdk` 1.x); **metrics and logs in Ruby are still experimental/in development** — check the status before using them in production. Check versions on RubyGems.
- **Docs:** https://opentelemetry.io/docs/languages/ruby/ · https://github.com/open-telemetry/opentelemetry-ruby-contrib

## 1. Detect

- **Manifests:** `Gemfile`, `Gemfile.lock`.
- **Existing instrumentation:** `opentelemetry-*`, `prometheus-client`, `yabeda-*`, `ddtrace`/`datadog`, `newrelic_rpm`, `sentry-ruby`, `elastic-apm`, `lograge`, `semantic_logger`.
- **Entries:** `config/routes.rb`, controllers, `Sidekiq::Job`/`include Sidekiq::Worker`, `ActiveJob`, consumers (`karafka`, `bunny`, `shoryuken`), `whenever`/`sidekiq-cron`, Rake tasks.
- **Exits:** `Net::HTTP`, `Faraday`, `HTTParty`, `excon`; ActiveRecord (`pg`, `mysql2`), `redis`; producers; `aws-sdk-*`; `ruby-openai`.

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
  c.use_all  # all instrumentations for the gems present; pass options per gem if needed
end
```

Variables: `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_TRACES_SAMPLER(_ARG)`.

## 3. Resource attributes

Through environment variables; or `c.service_name`, `c.service_version` and `c.resource = OpenTelemetry::SDK::Resources::Resource.create(...)`.

## 4. Auto-instrumentation

| Type | `opentelemetry-instrumentation-*` gem | Note |
|---|---|---|
| Server | `rails`, `action_pack`, `rack`, `sinatra` | `http.route` from Rails |
| HTTP client | `net_http`, `faraday`, `http`, `excon` | propagates to every destination |
| Database/cache | `active_record`, `pg`, `mysql2`, `redis` | |
| Jobs/queues | `sidekiq`, `active_job`, `bunny`, `ruby_kafka`/`rdkafka`, `aws_sdk` | Sidekiq propagates through the job payload |

## 5. Metrics

The OTel metrics SDK in Ruby (`opentelemetry-metrics-sdk`) exists but is not stable. In production, consider:

- **keeping** `prometheus-client`/`yabeda` if the project already uses it (project standard);
- **or** metrics derived from spans (`spanmetrics` in the Collector) for RED.

If you use the OTel metrics SDK, check the API of the version; the model is the same (counter, histogram with unit `s` and semconv buckets, observable gauge).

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

**Manual propagation:**

```ruby
headers = {}
OpenTelemetry.propagation.inject(headers)                  # producer
ctx = OpenTelemetry.propagation.extract(message.headers)   # consumer
link = OpenTelemetry::Trace::Link.new(OpenTelemetry::Trace.current_span(ctx).context)
TRACER.in_span("process orders", kind: :consumer, links: [link]) { handle(message) }
```

**Context:** fiber/thread-local. New threads do not inherit it — capture `OpenTelemetry::Context.current` and use `OpenTelemetry::Context.with_current(ctx) { … }` in the thread.

## 7. Logs

- JSON with `lograge` (requests) or `semantic_logger`; inject the current trace:

```ruby
span_ctx = OpenTelemetry::Trace.current_span.context
Rails.logger.error({ msg: "payment failed", "order.id" => order.id, "error.type" => "timeout",
                     trace_id: span_ctx.hex_trace_id, span_id: span_ctx.hex_span_id }.to_json)
```

- Default: stdout + `filelog`.

## 8. Errors

- Rails: `rescue_from` in `ApplicationController` (logs once, records on the span, responds); the instrumentation marks 5xx.
- `error.type` = `e.class.name`.
- Sidekiq: error middleware / `error_handlers`; record it and let Sidekiq's retry act (span per attempt).

## 9. Coexistence

`ddtrace`/`newrelic_rpm` instrumenting the same gems: do not enable both. `yabeda`/`prometheus-client`: keep them.

## 10. Shutting down safely

`at_exit { OpenTelemetry.tracer_provider.shutdown }`; Rake tasks and scripts: `force_flush` at the end.

## 11. Tests

```ruby
EXPORTER = OpenTelemetry::SDK::Trace::Export::InMemorySpanExporter.new
OpenTelemetry::SDK.configure do |c|
  c.add_span_processor(OpenTelemetry::SDK::Trace::Export::SimpleSpanProcessor.new(EXPORTER))
end
# …
expect(EXPORTER.finished_spans.first.name).to eq("checkout.payment.authorize")
```

## 12. Pitfalls

- **Puma in cluster mode / Unicorn (fork):** configure the SDK **after** the fork, in `on_worker_boot` (Puma) / `after_fork` (Unicorn); otherwise the export processor dies in the fork.
- **Sidekiq:** initialize in the Sidekiq process too (the Rails initializer runs there; standalone scripts do not).
- `use_all` instruments a lot: turn off what is noisy per gem.

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

```bash
OTEL_TRACES_EXPORTER=console bin/rails server
# or with the local stack and Grafana
```
