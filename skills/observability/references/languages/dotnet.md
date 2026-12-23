# .NET

Focus frameworks: ASP.NET Core, Worker Services.

## 0. Header

- **Checked in:** 2026-11, against opentelemetry.io/docs/languages/dotnet and learn.microsoft.com.
- **Versions:** `OpenTelemetry.*` packages 1.x (stable); instrumentations 1.x/beta. Bucket advice (`InstrumentAdvice`) and `Activity.AddException` require .NET 9+. Check on NuGet before pinning.
- **Docs:** https://opentelemetry.io/docs/languages/dotnet/ · https://learn.microsoft.com/dotnet/core/diagnostics/observability-with-otel

## 1. Detect

- **Manifests:** `*.csproj`, `Directory.Packages.props`, `global.json`.
- **Existing instrumentation:** `OpenTelemetry.*`, `prometheus-net`, `App.Metrics`, `Datadog.Trace`, `NewRelic.Agent`, `Sentry`, `Elastic.Apm`, Application Insights (`Microsoft.ApplicationInsights.*`, `Azure.Monitor.OpenTelemetry.*`).
- **Entries:** `app.MapGet/MapPost`, controllers `[HttpGet]`/`[Route]`, gRPC `MapGrpcService`, `BackgroundService`, `IHostedService`, consumers (MassTransit, Confluent.Kafka, Azure Service Bus), Hangfire/Quartz.
- **Exits:** `HttpClient`/`IHttpClientFactory`, EF Core, `SqlClient`, Npgsql, StackExchange.Redis, producers, AWS/Azure SDKs, LLM SDKs (Azure OpenAI, Semantic Kernel).

## 2. Setup

```csharp
// Program.cs  — packages: OpenTelemetry.Extensions.Hosting, OpenTelemetry.Exporter.OpenTelemetryProtocol,
//              OpenTelemetry.Instrumentation.AspNetCore, .Http, .Runtime
builder.Services.AddOpenTelemetry()
    .ConfigureResource(r => r.AddService("checkout"))          // or just OTEL_SERVICE_NAME
    .WithTracing(t => t
        .AddAspNetCoreInstrumentation()
        .AddHttpClientInstrumentation()
        .AddSource("Checkout"))                                // custom ActivitySource
    .WithMetrics(m => m
        .AddAspNetCoreInstrumentation()
        .AddHttpClientInstrumentation()
        .AddRuntimeInstrumentation()
        .AddMeter("Checkout"))                                 // custom Meter
    .WithLogging()
    .UseOtlpExporter();                                        // OTLP for all three signals, reads OTEL_EXPORTER_OTLP_*
```

**Without changing code:** OpenTelemetry .NET Automatic Instrumentation (CLR profiler configured through environment variables / an install script) — useful when the code cannot be changed.

## 3. Resource attributes

`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` are read; `AddService(serviceName, serviceVersion: …)` in code. Version from the assembly (`Assembly.GetEntryAssembly()?.GetName().Version`).

## 4. Auto-instrumentation

| Type | Package | Note |
|---|---|---|
| HTTP server | `OpenTelemetry.Instrumentation.AspNetCore` | ASP.NET Core 8+ emits `http.server.request.duration` natively (Meter `Microsoft.AspNetCore.Hosting`); `http.route` from the endpoint |
| HTTP client | `OpenTelemetry.Instrumentation.Http` | propagates to every destination — use `FilterHttpRequestMessage` to avoid creating the span, or strip headers for third parties |
| Database | `OpenTelemetry.Instrumentation.SqlClient`, `.EntityFrameworkCore`, Npgsql (`AddNpgsql()`), `StackExchangeRedis` | |
| gRPC | `GrpcNetClient` + AspNetCore | |
| Queue | MassTransit, Azure Service Bus and others emit `Activity` natively — add their `ActivitySource` with `AddSource` | |
| Runtime | `OpenTelemetry.Instrumentation.Runtime` (.NET 9+ also has native runtime metrics) | |

## 5. Metrics

.NET uses the native `System.Diagnostics.Metrics` APIs (OTel collects from them):

```csharp
public sealed class CheckoutMetrics
{
    private static readonly double[] SecondsBuckets =
        [0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10];

    public Histogram<double> PaymentDuration { get; }
    public Counter<long> OrdersCreated { get; }

    public CheckoutMetrics(IMeterFactory factory, ConnectionPool pool)
    {
        var meter = factory.Create("Checkout");
        PaymentDuration = meter.CreateHistogram<double>("checkout.payment.duration", unit: "s",
            description: "Time to authorize the payment",
            advice: new InstrumentAdvice<double> { HistogramBucketBoundaries = SecondsBuckets });   // .NET 9+
        OrdersCreated = meter.CreateCounter<long>("checkout.orders.created", unit: "{order}");
        meter.CreateObservableGauge("checkout.pool.connections.used", () => pool.InUse, unit: "{connection}");
    }
}

metrics.OrdersCreated.Add(1, new KeyValuePair<string, object?>("checkout.payment.method", "pix"));
```

**Views** (before .NET 9, or for third-party metrics):

```csharp
.WithMetrics(m => m.AddView("http.server.request.duration",
    new ExplicitBucketHistogramConfiguration { Boundaries = SecondsBuckets }))
```

**Temporality:** `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE`.

## 6. Traces

In .NET, **span = `Activity`**, tracer = `ActivitySource`:

```csharp
private static readonly ActivitySource Source = new("Checkout");

public async Task<Authorization> AuthorizeAsync(Order order)
{
    using var activity = Source.StartActivity("checkout.payment.authorize");   // null if nobody is listening
    activity?.SetTag("order.id", order.Id);
    try
    {
        return await _gateway.AuthorizeAsync(order);
    }
    catch (GatewayTimeoutException ex)
    {
        activity?.AddException(ex);                       // .NET 9+; before: RecordException (OTel extension)
        activity?.SetStatus(ActivityStatusCode.Error, "gateway timeout");
        throw;
    }
}
```

**Manual propagation (queue):**

```csharp
var propagator = Propagators.DefaultTextMapPropagator;
// producer
using var send = Source.StartActivity("send orders", ActivityKind.Producer);
propagator.Inject(new PropagationContext(send?.Context ?? default, Baggage.Current), headers,
    (h, k, v) => h[k] = v);
// consumer
var parent = propagator.Extract(default, headers, (h, k) => h.TryGetValue(k, out var v) ? [v] : []);
using var process = Source.StartActivity("process orders", ActivityKind.Consumer,
    parentContext: default, links: [new ActivityLink(parent.ActivityContext)]);
```

**Async context:** `Activity.Current` is `AsyncLocal` — it crosses `async/await` and `Task.Run`. Beware of threads created by hand and callbacks from native libraries.

## 7. Logs

- `ILogger` with **message templates** (constant, with named placeholders — already structured):
  `logger.LogError(ex, "Payment failed for {OrderId} with {ErrorType}", order.Id, "timeout");`
- Correlation: with `.WithLogging()`, logs exported through OTLP carry `trace_id`/`span_id`. For JSON on stdout: `builder.Logging.AddJsonConsole(o => o.IncludeScopes = true)` + `ActivityTrackingOptions` (`TraceId | SpanId`).
- `[LoggerMessage]` source generator for high-volume logs.

## 8. Errors

- `app.UseExceptionHandler()` + `ProblemDetails`: logs once, records on `Activity.Current`, responds 500.
- AspNetCore instrumentation: `RecordException = true` in the options to record the exception on the span.
- `error.type` = `ex.GetType().FullName`.

## 9. Coexisting with what is already there

- `prometheus-net`: keep it or use OTel's Prometheus exporter (`OpenTelemetry.Exporter.Prometheus.AspNetCore`) — do not expose the same metrics twice.
- Classic Application Insights vs the `Azure.Monitor.OpenTelemetry.AspNetCore` distro: see `backends/azure-monitor.md`.
- `Datadog.Trace`/NewRelic: do not instrument the same libraries with two agents.

## 10. Shutting down safely

The generic host disposes (`Dispose`) the providers on shutdown (flush). In console apps/jobs without a host: `using var tracerProvider = Sdk.CreateTracerProviderBuilder()…Build();` and `ForceFlush()` before exiting.

## 11. Tests

```csharp
var exported = new List<Activity>();
using var tp = Sdk.CreateTracerProviderBuilder()
    .AddSource("Checkout").AddInMemoryExporter(exported).Build();

await service.AuthorizeAsync(order);
Assert.Equal("checkout.payment.authorize", exported.Single().DisplayName);
```

Metrics: `AddInMemoryExporter(List<Metric>)` + `ForceFlush()`; or `MetricCollector<T>` (`Microsoft.Extensions.Diagnostics.Testing`).

## 12. Pitfalls

- `StartActivity` returns **null** if the source was not registered with `AddSource` — use `?.` and check the name.
- Custom `Meter` not collected without `AddMeter("Checkout")`.
- Names: `Activity.DisplayName` is the span name; `OperationName` is the original name.
- `HttpClient` created with `new` repeatedly: use `IHttpClientFactory` (the instrumentation covers both).

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317 dotnet run
```

Quick alternative: the Aspire Dashboard (`mcr.microsoft.com/dotnet/aspire-dashboard`) receives OTLP and shows traces, metrics and logs; or the local stack (`docker-compose.observability.yaml`).
