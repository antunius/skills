# Rust

Focus frameworks: axum, tonic, tokio.

## 0. Header

- **Checked in:** 2026-11, against opentelemetry.io/docs/languages/rust and docs.rs.
- **Versions:** the `opentelemetry`, `opentelemetry_sdk`, `opentelemetry-otlp` crates are still 0.x — **the API changes between minor versions** (builder names, `SdkTracerProvider`, `Resource::builder()`). `tracing-opentelemetry` has to match the `opentelemetry` version. Check on docs.rs before writing code and copy the examples for the project's version.
- **Docs:** https://opentelemetry.io/docs/languages/rust/ · https://docs.rs/opentelemetry-otlp · https://docs.rs/tracing-opentelemetry

## 1. Detect

- **Manifest:** `Cargo.toml`/`Cargo.lock`.
- **Existing instrumentation:** `tracing`, `tracing-subscriber`, `tracing-opentelemetry`, `opentelemetry*`, `metrics`/`metrics-exporter-prometheus`, `prometheus`, `sentry`.
- **Entries:** `Router::new().route("/users/{id}", get(…))` (axum), `tonic::transport::Server`, consumers (`rdkafka`, `lapin`), `tokio-cron-scheduler`.
- **Exits:** `reqwest`, `hyper` client, `sqlx`, `diesel`, `redis`, `rdkafka` producer, `aws-sdk-*`.

## 2. Setup

The standard in Rust is the **`tracing`** ecosystem for spans and logs, with `tracing-opentelemetry` as the bridge to OTel.

```rust
// telemetry.rs — names valid for opentelemetry 0.28+; check the version
use opentelemetry::{global, trace::TracerProvider as _};
use opentelemetry_sdk::{trace::SdkTracerProvider, metrics::SdkMeterProvider, Resource};
use opentelemetry_otlp::{SpanExporter, MetricExporter};
use tracing_subscriber::{layer::SubscriberExt, util::SubscriberInitExt, EnvFilter};

pub fn init() -> anyhow::Result<(SdkTracerProvider, SdkMeterProvider)> {
    let resource = Resource::builder().build();        // reads OTEL_SERVICE_NAME / OTEL_RESOURCE_ATTRIBUTES
    let tracer_provider = SdkTracerProvider::builder()
        .with_batch_exporter(SpanExporter::builder().with_tonic().build()?)
        .with_resource(resource.clone())
        .build();
    let meter_provider = SdkMeterProvider::builder()
        .with_periodic_exporter(MetricExporter::builder().with_tonic().build()?)
        .with_resource(resource)
        .build();
    global::set_tracer_provider(tracer_provider.clone());
    global::set_meter_provider(meter_provider.clone());
    global::set_text_map_propagator(opentelemetry_sdk::propagation::TraceContextPropagator::new());

    tracing_subscriber::registry()
        .with(EnvFilter::from_default_env())
        .with(tracing_opentelemetry::layer().with_tracer(tracer_provider.tracer("checkout")))
        .with(tracing_subscriber::fmt::layer().json())     // JSON logs on stdout
        .init();
    Ok((tracer_provider, meter_provider))
}
```

## 3. Resource attributes

`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` (read by the default detector). `service.version` from `env!("CARGO_PKG_VERSION")` through `Resource::builder().with_attribute(KeyValue::new("service.version", …))`.

## 4. Auto-instrumentation

There is no agent-based auto-instrumentation; use layers/middlewares:

| Type | Crate | Note |
|---|---|---|
| axum/hyper server | `tower-http` `TraceLayer` with a custom `make_span_with`, or crates such as `axum-tracing-opentelemetry` | **`http.route`**: use axum's `MatchedPath`, never `uri.path()` |
| reqwest | `reqwest-tracing` (`reqwest-middleware`) | context propagation |
| tonic | interceptors / `tower` layers; community crates | |
| sqlx | sqlx's native `tracing` spans (configurable level) | |

```rust
let app = Router::new()
    .route("/checkout", post(checkout))
    .layer(TraceLayer::new_for_http().make_span_with(|req: &Request<_>| {
        let route = req.extensions().get::<MatchedPath>().map(|m| m.as_str()).unwrap_or("");
        tracing::info_span!("http.request", otel.name = %format!("{} {}", req.method(), route),
            otel.kind = "server", http.request.method = %req.method(), http.route = route,
            http.response.status_code = tracing::field::Empty)
    }));
```

## 5. Metrics

```rust
use opentelemetry::{global, KeyValue};

let meter = global::meter("checkout");
let payment_duration = meter.f64_histogram("checkout.payment.duration")
    .with_unit("s").with_description("Time to authorize the payment")
    .with_boundaries(vec![0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0])
    .build();
let orders_created = meter.u64_counter("checkout.orders.created").with_unit("{order}").build();
let _pool = meter.i64_observable_gauge("checkout.pool.connections.used").with_unit("{connection}")
    .with_callback(move |o| o.observe(pool.in_use() as i64, &[])).build();

orders_created.add(1, &[KeyValue::new("checkout.payment.method", "pix")]);
```

Views: `SdkMeterProvider::builder().with_view(...)` (evolving API — check). Temporality in the exporter builder.

## 6. Traces

With `tracing`:

```rust
#[tracing::instrument(name = "checkout.payment.authorize", skip(order), fields(order.id = %order.id), err)]
async fn authorize(order: &Order) -> Result<Authorization, PaymentError> {
    gateway.authorize(order).await
}
```

`err` records the error and marks the span; the `otel.name`, `otel.kind`, `otel.status_code` fields control the OTel span.

**Manual propagation (queue):**

```rust
use opentelemetry::{global, propagation::{Injector, Extractor}};
use tracing_opentelemetry::OpenTelemetrySpanExt;

// producer
let cx = tracing::Span::current().context();
let mut headers = HashMap::new();
global::get_text_map_propagator(|p| p.inject_context(&cx, &mut headers));

// consumer
let parent = global::get_text_map_propagator(|p| p.extract(&headers));
let span = tracing::info_span!("process orders", otel.kind = "consumer");
span.add_link(parent.span().span_context().clone());   // or span.set_parent(parent)
```

**Async context:** `tracing` spans do not cross `tokio::spawn` by themselves — use `.instrument(span)` or `.in_current_span()` on the future.

## 7. Logs

`tracing` events (`tracing::error!(order.id = %id, error.type = "timeout", "payment failed")`) come out as JSON through `fmt::layer().json()` with the current span; for `trace_id` in the JSON, use a formatter that reads the span's OTel context (community crates) or export logs through OTLP with `opentelemetry-appender-tracing`.

## 8. Errors

- axum handlers return `Result<_, AppError>`; implement `IntoResponse` for `AppError`, recording on the current span and logging once.
- `error.type`: stable name of the error enum variant (`"PaymentError::Timeout"` or `"timeout"`), never `to_string()`.
- `panic`: `std::panic::set_hook` records and flushes; `tower_http::catch_panic`.

## 9. Coexisting with what is already there

- `metrics` + `metrics-exporter-prometheus`: keep them; do not duplicate.
- `tracing` already in use without OTel: just add the `tracing-opentelemetry` layer.

## 10. Shutting down safely

`tracer_provider.shutdown()` and `meter_provider.shutdown()` at the end of `main` and in the signal handler (`tokio::signal::ctrl_c`).

## 11. Tests

`opentelemetry_sdk` with the `testing` feature: `InMemorySpanExporter` + `SdkTracerProvider::builder().with_simple_exporter(exporter.clone())`; check `exporter.get_finished_spans()`. Metrics: `InMemoryMetricExporter`.

## 12. Pitfalls

- **Mismatched versions** between `opentelemetry`, `opentelemetry_sdk`, `opentelemetry-otlp` and `tracing-opentelemetry` → confusing type errors. Align them all.
- `tokio::spawn` without `.instrument()` loses the context.
- `uri.path()` as the route → cardinality.
- The `tonic` exporter needs an active tokio runtime.

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

```bash
OTEL_SERVICE_NAME=checkout OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317 RUST_LOG=info cargo run
```

With the local stack up, check traces and metrics in Grafana.
