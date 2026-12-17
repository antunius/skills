# Go

Frameworks foco: `net/http`, gin, echo, gRPC, `database/sql`.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra opentelemetry.io/docs/languages/go.
- **Versões:** `go.opentelemetry.io/otel` e SDK 1.x (estáveis para traces e métricas); contrib (`otelhttp`, `otelgrpc`…) 0.x, casado com o SDK. Logs (bridges e SDK de logs) ainda evoluem. Confira as versões em pkg.go.dev antes de fixar.
- **Docs:** https://opentelemetry.io/docs/languages/go/ · https://github.com/open-telemetry/opentelemetry-go-contrib
- Se a versão do projeto for diferente, confira o changelog antes de escrever código.

## 1. Detectar

- **Manifesto:** `go.mod`.
- **Instrumentação existente:** `go.opentelemetry.io/otel`, `github.com/prometheus/client_golang`, `gopkg.in/DataDog/dd-trace-go`/`github.com/DataDog/dd-trace-go`, `github.com/newrelic/go-agent`, `github.com/getsentry/sentry-go`.
- **Entradas:** `http.HandleFunc`, `mux.Handle`, `http.NewServeMux` com padrões (`"GET /users/{id}"`), `gin.Engine` (`r.GET`), `echo.New()`, `grpc.NewServer`, consumers (`sarama`, `franz-go`, `segmentio/kafka-go`, `amqp091-go`, SQS), `robfig/cron`.
- **Saídas:** `http.Client`/`http.DefaultClient`, `sql.Open`, `pgx`, `go-redis`, `mongo-driver`, producers, `aws-sdk-go-v2`, SDKs de LLM.

## 2. Setup

Go **não tem** auto-instrumentação dentro do processo como Java/Python: instrumente com wrappers do contrib. Alternativas sem mudar código: instrumentação por **eBPF** (projeto `opentelemetry-go-instrumentation`) e instrumentação em tempo de compilação — ambas ainda amadurecendo; confira o status.

```go
// telemetry.go
package telemetry

import (
	"context"
	"errors"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/exporters/otlp/otlpmetric/otlpmetricgrpc"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracegrpc"
	"go.opentelemetry.io/otel/propagation"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

// Setup configura traces e métricas a partir das variáveis OTEL_*. Retorna shutdown.
func Setup(ctx context.Context) (func(context.Context) error, error) {
	res, err := resource.New(ctx, resource.WithFromEnv(), resource.WithTelemetrySDK(), resource.WithHost())
	if err != nil {
		return nil, err
	}
	texp, err := otlptracegrpc.New(ctx)
	if err != nil {
		return nil, err
	}
	tp := sdktrace.NewTracerProvider(sdktrace.WithBatcher(texp), sdktrace.WithResource(res))
	otel.SetTracerProvider(tp)
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(
		propagation.TraceContext{}, propagation.Baggage{}))

	mexp, err := otlpmetricgrpc.New(ctx)
	if err != nil {
		return nil, err
	}
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(sdkmetric.NewPeriodicReader(mexp)),
		sdkmetric.WithResource(res))
	otel.SetMeterProvider(mp)

	return func(ctx context.Context) error {
		return errors.Join(tp.Shutdown(ctx), mp.Shutdown(ctx))
	}, nil
}
```

Variáveis: `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_TRACES_SAMPLER(_ARG)`. O pacote `autoexport` do contrib escolhe exporters por variável de ambiente (`OTEL_TRACES_EXPORTER=otlp|console|none`).

## 3. Resource attributes

`resource.WithFromEnv()` lê `OTEL_SERVICE_NAME` e `OTEL_RESOURCE_ATTRIBUTES`. Defina `service.version` pelo build (`-ldflags "-X main.version=…"`) e passe com `resource.WithAttributes(semconv.ServiceVersion(version))`.

## 4. Auto-instrumentação (wrappers)

| Tipo | Pacote | Observação |
|---|---|---|
| Servidor HTTP | `go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp` (`otelhttp.NewHandler`) | **garanta `http.route`**: com `ServeMux` de padrões (Go 1.22+), confira se a versão do `otelhttp` usa `r.Pattern`; senão, defina o nome/rota por handler |
| gin / echo | `…/github.com/gin-gonic/gin/otelgin`, `…/labstack/echo/otelecho` | preenchem rota |
| Cliente HTTP | `otelhttp.NewTransport(http.DefaultTransport)` | injeta em todo destino — use um client separado para terceiros sem o transport, ou filtre |
| gRPC | `…/google.golang.org/grpc/otelgrpc` via `grpc.StatsHandler(otelgrpc.NewServerHandler())` / `NewClientHandler()` | |
| SQL | `github.com/XSAM/otelsql` | envolve `database/sql` |
| Redis | `github.com/redis/go-redis/extra/redisotel` | |
| Kafka/AMQP | varia por biblioteca; frequentemente manual (seção 6) | |

```go
mux := http.NewServeMux()
mux.HandleFunc("POST /checkout", checkoutHandler)
srv := &http.Server{Addr: ":8080", Handler: otelhttp.NewHandler(mux, "server")}

client := &http.Client{Transport: otelhttp.NewTransport(http.DefaultTransport)}   // só para serviços internos
```

## 5. Métricas

```go
var meter = otel.Meter("checkout")

var secondsBuckets = []float64{0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10}

paymentDuration, _ := meter.Float64Histogram("checkout.payment.duration",
	metric.WithUnit("s"), metric.WithDescription("Tempo para autorizar o pagamento"),
	metric.WithExplicitBucketBoundaries(secondsBuckets...))
ordersCreated, _ := meter.Int64Counter("checkout.orders.created", metric.WithUnit("{order}"))
_, _ = meter.Int64ObservableGauge("checkout.pool.connections.used", metric.WithUnit("{connection}"),
	metric.WithInt64Callback(func(_ context.Context, o metric.Int64Observer) error {
		o.Observe(int64(db.Stats().InUse))
		return nil
	}))

ordersCreated.Add(ctx, 1, metric.WithAttributes(attribute.String("checkout.payment.method", "pix")))
```

**Views:**

```go
sdkmetric.NewMeterProvider(
	sdkmetric.WithView(sdkmetric.NewView(
		sdkmetric.Instrument{Name: "http.server.request.duration"},
		sdkmetric.Stream{Aggregation: sdkmetric.AggregationExplicitBucketHistogram{Boundaries: secondsBuckets}},
	)),
	sdkmetric.WithView(sdkmetric.NewView(
		sdkmetric.Instrument{Name: "http.client.request.duration"},
		sdkmetric.Stream{AttributeFilter: attribute.NewAllowKeysFilter(
			"http.request.method", "server.address", "http.response.status_code", "error.type")},
	)),
	// …
)
```

**Temporality:** `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE` ou `otlpmetricgrpc.WithTemporalitySelector`.

## 6. Traces

```go
var tracer = otel.Tracer("checkout")

func AuthorizePayment(ctx context.Context, o Order) error {
	ctx, span := tracer.Start(ctx, "checkout.payment.authorize",
		trace.WithAttributes(attribute.String("order.id", o.ID)))
	defer span.End()

	if err := gateway.Authorize(ctx, o); err != nil {
		span.RecordError(err)
		span.SetStatus(codes.Error, "authorize failed")
		return err
	}
	return nil
}
```

**Propagação manual (fila):**

```go
// producer
ctx, span := tracer.Start(ctx, "send orders", trace.WithSpanKind(trace.SpanKindProducer))
defer span.End()
carrier := propagation.MapCarrier{}
otel.GetTextMapPropagator().Inject(ctx, carrier)
msg.Headers = toHeaders(carrier)

// consumer
remote := otel.GetTextMapPropagator().Extract(context.Background(), propagation.MapCarrier(fromHeaders(msg)))
ctx, span := tracer.Start(context.Background(), "process orders",
	trace.WithSpanKind(trace.SpanKindConsumer),
	trace.WithLinks(trace.LinkFromContext(remote)))
defer span.End()
```

**Contexto:** em Go o contexto é explícito. **Toda** função que faz I/O recebe `ctx context.Context` e repassa; uma goroutine iniciada com `context.Background()` perde o trace. Use `go worker(ctx, …)`.

## 7. Logs

`log/slog` com contexto (`slog.InfoContext(ctx, …)`) e um handler que extrai `trace_id`/`span_id`:

```go
type traceHandler struct{ slog.Handler }

func (h traceHandler) Handle(ctx context.Context, r slog.Record) error {
	if sc := trace.SpanContextFromContext(ctx); sc.IsValid() {
		r.AddAttrs(slog.String("trace_id", sc.TraceID().String()), slog.String("span_id", sc.SpanID().String()))
	}
	return h.Handler.Handle(ctx, r)
}

logger := slog.New(traceHandler{slog.NewJSONHandler(os.Stdout, nil)})
logger.ErrorContext(ctx, "payment failed", "order.id", o.ID, "error.type", "timeout")
```

Envio via OTLP: bridge `go.opentelemetry.io/contrib/bridges/otelslog` com o SDK de logs (confira a estabilidade). Padrão em projeto novo: JSON no stdout + `filelog`.

## 8. Erros

- Handler HTTP: middleware que captura `panic` (`recover`), registra no span, loga uma vez e responde 500.
- `error.type`: Go não tem classes; use o tipo concreto (`fmt.Sprintf("%T", err)` após `errors.As` para tipos conhecidos) ou valores fixos do domínio (`timeout`, `"503"`). Nunca `err.Error()`.
- `context.DeadlineExceeded` → `timeout`; `context.Canceled` → cancelamento (fora do SLI).

## 9. Convivência com o que já existe

- `client_golang` (Prometheus): mantenha; métricas novas no padrão existente. Para enviar as métricas OTel ao mesmo endpoint `/metrics`, há o exporter `go.opentelemetry.io/otel/exporters/prometheus`.
- `dd-trace-go`: não instrumente o mesmo handler com os dois; use o modo OTel do dd-trace ou migre por etapas.

## 10. Desligar com segurança

```go
shutdown, err := telemetry.Setup(ctx)
// …
ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
defer cancel()
<-ctx.Done()
_ = shutdown(context.Background())   // flush de spans e métricas
```

## 11. Testes

```go
import "go.opentelemetry.io/otel/sdk/trace/tracetest"

func TestAuthorize(t *testing.T) {
	rec := tracetest.NewSpanRecorder()
	tp := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(rec))
	tracer = tp.Tracer("test")
	_ = AuthorizePayment(context.Background(), Order{ID: "1"})
	spans := rec.Ended()
	if spans[0].Name() != "checkout.payment.authorize" { t.Fatal(spans[0].Name()) }
}

// métricas
reader := sdkmetric.NewManualReader()
mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
var rm metricdata.ResourceMetrics
_ = reader.Collect(ctx, &rm)
```

## 12. Armadilhas

- **Sem `ctx` = sem trace.** Goroutines, callbacks e funções sem `ctx` quebram a árvore.
- **`span.End()` esquecido** em caminho de erro: use `defer`.
- `http.route` vazio ou com path cru se o wrapper não conhece a rota (seção 4).
- `otelhttp.NewTransport` em cliente usado para terceiros propaga `traceparent` para fora.
- Histograma sem buckets explícitos usa os padrões em ms — com unidade `s`, defina buckets.

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

```bash
OTEL_SERVICE_NAME=checkout OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317 OTEL_EXPORTER_OTLP_INSECURE=true go run ./cmd/server
```

Com a stack local (`docker-compose.observability.yaml`) no ar, faça uma requisição e confira o trace e as métricas no Grafana local.
