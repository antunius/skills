# Go

Focus frameworks: `net/http`, gin, echo, gRPC, `database/sql`.

## 0. Header

- **Checked in:** 2026-11, against opentelemetry.io/docs/languages/go.
- **Versions:** `go.opentelemetry.io/otel` and SDK 1.x (stable for traces and metrics); contrib (`otelhttp`, `otelgrpc`…) 0.x, matched with the SDK. Logs (bridges and logs SDK) are still evolving. Check the versions on pkg.go.dev before pinning.
- **Docs:** https://opentelemetry.io/docs/languages/go/ · https://github.com/open-telemetry/opentelemetry-go-contrib
- If the project's version is different, check the changelog before writing code.

## 1. Detect

- **Manifesto:** `go.mod`.
- **Existing instrumentation:** `go.opentelemetry.io/otel`, `github.com/prometheus/client_golang`, `gopkg.in/DataDog/dd-trace-go`/`github.com/DataDog/dd-trace-go`, `github.com/newrelic/go-agent`, `github.com/getsentry/sentry-go`.
- **Entries:** `http.HandleFunc`, `mux.Handle`, `http.NewServeMux` with patterns (`"GET /users/{id}"`), `gin.Engine` (`r.GET`), `echo.New()`, `grpc.NewServer`, consumers (`sarama`, `franz-go`, `segmentio/kafka-go`, `amqp091-go`, SQS), `robfig/cron`.
- **Exits:** `http.Client`/`http.DefaultClient`, `sql.Open`, `pgx`, `go-redis`, `mongo-driver`, producers, `aws-sdk-go-v2`, LLM SDKs.

## 2. Setup

Go **does not have** in-process auto-instrumentation like Java/Python: instrument with the contrib wrappers. Alternatives without changing code: **eBPF** (`zero-code.md`, for a binary that cannot be rebuilt) and compile-time instrumentation (still maturing; check the status). With the code at hand, prefer the wrappers: neither gives business metrics.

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

// Setup configures traces and metrics from the OTEL_* variables. Returns shutdown.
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

Variables: `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_TRACES_SAMPLER(_ARG)`. The contrib `autoexport` package chooses exporters by environment variable (`OTEL_TRACES_EXPORTER=otlp|console|none`).

## 3. Resource attributes

`resource.WithFromEnv()` reads `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES`. Set `service.version` in the build (`-ldflags "-X main.version=…"`) and pass it with `resource.WithAttributes(semconv.ServiceVersion(version))`.

## 4. Auto-instrumentation (wrappers)

| Type | Package | Note |
|---|---|---|
| HTTP server | `go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp` (`otelhttp.NewHandler`) | **ensure `http.route`**: with a pattern `ServeMux` (Go 1.22+), check whether your `otelhttp` version uses `r.Pattern`; otherwise, set the name/route per handler |
| gin / echo | `…/github.com/gin-gonic/gin/otelgin`, `…/labstack/echo/otelecho` | fill in the route |
| HTTP client | `otelhttp.NewTransport(http.DefaultTransport)` | injects into every destination — use a separate client without the transport for third parties, or filter |
| gRPC | `…/google.golang.org/grpc/otelgrpc` through `grpc.StatsHandler(otelgrpc.NewServerHandler())` / `NewClientHandler()` | |
| SQL | `github.com/XSAM/otelsql` | wraps `database/sql` |
| Redis | `github.com/redis/go-redis/extra/redisotel` | |
| Kafka/AMQP | varies by library; often manual (section 6) | |

```go
mux := http.NewServeMux()
mux.HandleFunc("POST /checkout", checkoutHandler)
srv := &http.Server{Addr: ":8080", Handler: otelhttp.NewHandler(mux, "server")}

client := &http.Client{Transport: otelhttp.NewTransport(http.DefaultTransport)}   // internal services only
```

## 5. Metrics

```go
var meter = otel.Meter("checkout")

var secondsBuckets = []float64{0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10}

paymentDuration, _ := meter.Float64Histogram("checkout.payment.duration",
	metric.WithUnit("s"), metric.WithDescription("Time to authorize the payment"),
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

**Temporality:** `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE` or `otlpmetricgrpc.WithTemporalitySelector`.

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

**Manual propagation (queue):**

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

**Context:** in Go the context is explicit. **Every** function that does I/O receives `ctx context.Context` and passes it on; a goroutine started with `context.Background()` loses the trace. Use `go worker(ctx, …)`.

## 7. Logs

`log/slog` with context (`slog.InfoContext(ctx, …)`) and a handler that extracts `trace_id`/`span_id`:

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

Sending through OTLP: the `go.opentelemetry.io/contrib/bridges/otelslog` bridge with the logs SDK (check its stability). Default for a new project: JSON on stdout + `filelog`.

## 8. Errors

- HTTP handler: middleware that catches `panic` (`recover`), records on the span, logs once and responds 500.
- `error.type`: Go has no classes; use the concrete type (`fmt.Sprintf("%T", err)` after `errors.As` for known types) or fixed domain values (`timeout`, `"503"`). Never `err.Error()`.
- `context.DeadlineExceeded` → `timeout`; `context.Canceled` → cancellation (outside the SLI).

## 9. Coexisting with what is already there

- `client_golang` (Prometheus): keep it; new metrics follow the existing standard. To send the OTel metrics to the same `/metrics` endpoint, there is the `go.opentelemetry.io/otel/exporters/prometheus` exporter.
- `dd-trace-go`: do not instrument the same handler with both; use dd-trace's OTel mode or migrate in stages.

## 10. Shutting down safely

```go
shutdown, err := telemetry.Setup(ctx)
// …
ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
defer cancel()
<-ctx.Done()
_ = shutdown(context.Background())   // flushes spans and metrics
```

## 11. Tests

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

// metrics
reader := sdkmetric.NewManualReader()
mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
var rm metricdata.ResourceMetrics
_ = reader.Collect(ctx, &rm)
```

## 12. Pitfalls

- **No `ctx` = no trace.** Goroutines, callbacks and functions without `ctx` break the tree.
- **Forgotten `span.End()`** on an error path: use `defer`.
- `http.route` empty or with the raw path if the wrapper does not know the route (section 4).
- `otelhttp.NewTransport` on a client used for third parties propagates `traceparent` outside.
- A histogram without explicit buckets uses the defaults in ms — with unit `s`, define buckets.

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

```bash
OTEL_SERVICE_NAME=checkout OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317 OTEL_EXPORTER_OTLP_INSECURE=true go run ./cmd/server
```

With the local stack (`docker-compose.observability.yaml`) up, make a request and check the trace and the metrics in the local Grafana.
