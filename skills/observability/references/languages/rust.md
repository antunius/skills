# Rust

Frameworks foco: axum, tonic, tokio.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra opentelemetry.io/docs/languages/rust e docs.rs.
- **Versões:** crates `opentelemetry`, `opentelemetry_sdk`, `opentelemetry-otlp` ainda em 0.x — **a API muda entre versões menores** (nomes de builders, `SdkTracerProvider`, `Resource::builder()`). `tracing-opentelemetry` precisa casar com a versão de `opentelemetry`. Confira em docs.rs antes de escrever código e copie os exemplos da versão do projeto.
- **Docs:** https://opentelemetry.io/docs/languages/rust/ · https://docs.rs/opentelemetry-otlp · https://docs.rs/tracing-opentelemetry

## 1. Detectar

- **Manifesto:** `Cargo.toml`/`Cargo.lock`.
- **Instrumentação existente:** `tracing`, `tracing-subscriber`, `tracing-opentelemetry`, `opentelemetry*`, `metrics`/`metrics-exporter-prometheus`, `prometheus`, `sentry`.
- **Entradas:** `Router::new().route("/users/{id}", get(…))` (axum), `tonic::transport::Server`, consumers (`rdkafka`, `lapin`), `tokio-cron-scheduler`.
- **Saídas:** `reqwest`, `hyper` client, `sqlx`, `diesel`, `redis`, `rdkafka` producer, `aws-sdk-*`.

## 2. Setup

O padrão em Rust é o ecossistema **`tracing`** para spans e logs, com `tracing-opentelemetry` como ponte para OTel.

```rust
// telemetry.rs — nomes válidos para opentelemetry 0.28+; confira a versão
use opentelemetry::{global, trace::TracerProvider as _};
use opentelemetry_sdk::{trace::SdkTracerProvider, metrics::SdkMeterProvider, Resource};
use opentelemetry_otlp::{SpanExporter, MetricExporter};
use tracing_subscriber::{layer::SubscriberExt, util::SubscriberInitExt, EnvFilter};

pub fn init() -> anyhow::Result<(SdkTracerProvider, SdkMeterProvider)> {
    let resource = Resource::builder().build();        // lê OTEL_SERVICE_NAME / OTEL_RESOURCE_ATTRIBUTES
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
        .with(tracing_subscriber::fmt::layer().json())     // logs JSON no stdout
        .init();
    Ok((tracer_provider, meter_provider))
}
```

## 3. Resource attributes

`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` (lidos pelo detector padrão). `service.version` de `env!("CARGO_PKG_VERSION")` via `Resource::builder().with_attribute(KeyValue::new("service.version", …))`.

## 4. Auto-instrumentação

Não há auto-instrumentação por agente; use camadas/middlewares:

| Tipo | Crate | Observação |
|---|---|---|
| axum/hyper servidor | `tower-http` `TraceLayer` com `make_span_with` customizado, ou crates como `axum-tracing-opentelemetry` | **`http.route`**: use `MatchedPath` do axum, nunca `uri.path()` |
| reqwest | `reqwest-tracing` (`reqwest-middleware`) | propagação de contexto |
| tonic | interceptors / `tower` layers; crates da comunidade | |
| sqlx | spans `tracing` nativos do sqlx (nível configurável) | |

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

## 5. Métricas

```rust
use opentelemetry::{global, KeyValue};

let meter = global::meter("checkout");
let payment_duration = meter.f64_histogram("checkout.payment.duration")
    .with_unit("s").with_description("Tempo para autorizar o pagamento")
    .with_boundaries(vec![0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0])
    .build();
let orders_created = meter.u64_counter("checkout.orders.created").with_unit("{order}").build();
let _pool = meter.i64_observable_gauge("checkout.pool.connections.used").with_unit("{connection}")
    .with_callback(move |o| o.observe(pool.in_use() as i64, &[])).build();

orders_created.add(1, &[KeyValue::new("checkout.payment.method", "pix")]);
```

Views: `SdkMeterProvider::builder().with_view(...)` (API em evolução — confira). Temporality no builder do exporter.

## 6. Traces

Com `tracing`:

```rust
#[tracing::instrument(name = "checkout.payment.authorize", skip(order), fields(order.id = %order.id), err)]
async fn authorize(order: &Order) -> Result<Authorization, PaymentError> {
    gateway.authorize(order).await
}
```

`err` registra o erro e marca o span; campos `otel.name`, `otel.kind`, `otel.status_code` controlam o span OTel.

**Propagação manual (fila):**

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
span.add_link(parent.span().span_context().clone());   // ou span.set_parent(parent)
```

**Contexto assíncrono:** spans `tracing` não atravessam `tokio::spawn` sozinhos — use `.instrument(span)` ou `.in_current_span()` no future.

## 7. Logs

`tracing` events (`tracing::error!(order.id = %id, error.type = "timeout", "payment failed")`) saem como JSON pelo `fmt::layer().json()` com o span atual; para `trace_id` no JSON, use um formatter que leia o contexto OTel do span (crates da comunidade) ou exporte logs por OTLP via `opentelemetry-appender-tracing`.

## 8. Erros

- Handlers axum retornam `Result<_, AppError>`; implemente `IntoResponse` para `AppError` registrando no span atual e logando uma vez.
- `error.type`: nome estável da variante do enum de erro (`"PaymentError::Timeout"` ou `"timeout"`), nunca `to_string()`.
- `panic`: `std::panic::set_hook` registra e faz flush; `tower_http::catch_panic`.

## 9. Convivência com o que já existe

- `metrics` + `metrics-exporter-prometheus`: mantenha; não duplique.
- `tracing` já em uso sem OTel: só acrescente o layer `tracing-opentelemetry`.

## 10. Desligar com segurança

`tracer_provider.shutdown()` e `meter_provider.shutdown()` no fim do `main` e no handler de sinal (`tokio::signal::ctrl_c`).

## 11. Testes

`opentelemetry_sdk` com feature `testing`: `InMemorySpanExporter` + `SdkTracerProvider::builder().with_simple_exporter(exporter.clone())`; verifique `exporter.get_finished_spans()`. Métricas: `InMemoryMetricExporter`.

## 12. Armadilhas

- **Versões desencontradas** entre `opentelemetry`, `opentelemetry_sdk`, `opentelemetry-otlp` e `tracing-opentelemetry` → erros de tipos confusos. Alinhe todas.
- `tokio::spawn` sem `.instrument()` perde o contexto.
- `uri.path()` como rota → cardinalidade.
- Exporter `tonic` precisa de runtime tokio ativo.

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

```bash
OTEL_SERVICE_NAME=checkout OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317 RUST_LOG=info cargo run
```

Com a stack local no ar, confira traces e métricas no Grafana.
