# .NET

Frameworks foco: ASP.NET Core, Worker Services.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra opentelemetry.io/docs/languages/dotnet e learn.microsoft.com.
- **Versões:** pacotes `OpenTelemetry.*` 1.x (estáveis); instrumentações 1.x/beta. Advice de buckets (`InstrumentAdvice`) e `Activity.AddException` exigem .NET 9+. Confira no NuGet antes de fixar.
- **Docs:** https://opentelemetry.io/docs/languages/dotnet/ · https://learn.microsoft.com/dotnet/core/diagnostics/observability-with-otel

## 1. Detectar

- **Manifestos:** `*.csproj`, `Directory.Packages.props`, `global.json`.
- **Instrumentação existente:** `OpenTelemetry.*`, `prometheus-net`, `App.Metrics`, `Datadog.Trace`, `NewRelic.Agent`, `Sentry`, `Elastic.Apm`, Application Insights (`Microsoft.ApplicationInsights.*`, `Azure.Monitor.OpenTelemetry.*`).
- **Entradas:** `app.MapGet/MapPost`, controllers `[HttpGet]`/`[Route]`, gRPC `MapGrpcService`, `BackgroundService`, `IHostedService`, consumers (MassTransit, Confluent.Kafka, Azure Service Bus), Hangfire/Quartz.
- **Saídas:** `HttpClient`/`IHttpClientFactory`, EF Core, `SqlClient`, Npgsql, StackExchange.Redis, producers, AWS/Azure SDKs, SDKs de LLM (Azure OpenAI, Semantic Kernel).

## 2. Setup

```csharp
// Program.cs  — pacotes: OpenTelemetry.Extensions.Hosting, OpenTelemetry.Exporter.OpenTelemetryProtocol,
//              OpenTelemetry.Instrumentation.AspNetCore, .Http, .Runtime
builder.Services.AddOpenTelemetry()
    .ConfigureResource(r => r.AddService("checkout"))          // ou só OTEL_SERVICE_NAME
    .WithTracing(t => t
        .AddAspNetCoreInstrumentation()
        .AddHttpClientInstrumentation()
        .AddSource("Checkout"))                                // ActivitySource próprio
    .WithMetrics(m => m
        .AddAspNetCoreInstrumentation()
        .AddHttpClientInstrumentation()
        .AddRuntimeInstrumentation()
        .AddMeter("Checkout"))                                 // Meter próprio
    .WithLogging()
    .UseOtlpExporter();                                        // OTLP para os três sinais, lê OTEL_EXPORTER_OTLP_*
```

**Sem mudar código:** OpenTelemetry .NET Automatic Instrumentation (profiler do CLR configurado por variáveis de ambiente / script de instalação) — útil quando não se pode alterar o código.

## 3. Resource attributes

`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` são lidos; `AddService(serviceName, serviceVersion: …)` no código. Versão a partir do assembly (`Assembly.GetEntryAssembly()?.GetName().Version`).

## 4. Auto-instrumentação

| Tipo | Pacote | Observação |
|---|---|---|
| Servidor HTTP | `OpenTelemetry.Instrumentation.AspNetCore` | ASP.NET Core 8+ emite `http.server.request.duration` nativo (Meter `Microsoft.AspNetCore.Hosting`); `http.route` do endpoint |
| Cliente HTTP | `OpenTelemetry.Instrumentation.Http` | propaga para todo destino — use `FilterHttpRequestMessage` para não criar span ou retire headers para terceiros |
| Banco | `OpenTelemetry.Instrumentation.SqlClient`, `.EntityFrameworkCore`, Npgsql (`AddNpgsql()`), `StackExchangeRedis` | |
| gRPC | `GrpcNetClient` + AspNetCore | |
| Fila | MassTransit, Azure Service Bus e outros emitem `Activity` nativamente — adicione o `ActivitySource` deles com `AddSource` | |
| Runtime | `OpenTelemetry.Instrumentation.Runtime` (.NET 9+ também tem métricas de runtime nativas) | |

## 5. Métricas

O .NET usa as APIs nativas `System.Diagnostics.Metrics` (o OTel coleta delas):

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
            description: "Tempo para autorizar o pagamento",
            advice: new InstrumentAdvice<double> { HistogramBucketBoundaries = SecondsBuckets });   // .NET 9+
        OrdersCreated = meter.CreateCounter<long>("checkout.orders.created", unit: "{order}");
        meter.CreateObservableGauge("checkout.pool.connections.used", () => pool.InUse, unit: "{connection}");
    }
}

metrics.OrdersCreated.Add(1, new KeyValuePair<string, object?>("checkout.payment.method", "pix"));
```

**Views** (antes do .NET 9, ou para métricas de terceiros):

```csharp
.WithMetrics(m => m.AddView("http.server.request.duration",
    new ExplicitBucketHistogramConfiguration { Boundaries = SecondsBuckets }))
```

**Temporality:** `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE`.

## 6. Traces

No .NET, **span = `Activity`**, tracer = `ActivitySource`:

```csharp
private static readonly ActivitySource Source = new("Checkout");

public async Task<Authorization> AuthorizeAsync(Order order)
{
    using var activity = Source.StartActivity("checkout.payment.authorize");   // null se ninguém escuta
    activity?.SetTag("order.id", order.Id);
    try
    {
        return await _gateway.AuthorizeAsync(order);
    }
    catch (GatewayTimeoutException ex)
    {
        activity?.AddException(ex);                       // .NET 9+; antes: RecordException (extensão OTel)
        activity?.SetStatus(ActivityStatusCode.Error, "gateway timeout");
        throw;
    }
}
```

**Propagação manual (fila):**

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

**Contexto assíncrono:** `Activity.Current` é `AsyncLocal` — atravessa `async/await` e `Task.Run`. Cuidado com threads criadas à mão e callbacks de bibliotecas nativas.

## 7. Logs

- `ILogger` com **message templates** (constantes, com placeholders nomeados — já estruturado):
  `logger.LogError(ex, "Payment failed for {OrderId} with {ErrorType}", order.Id, "timeout");`
- Correlação: com `.WithLogging()`, os logs exportados por OTLP levam `trace_id`/`span_id`. Para stdout JSON: `builder.Logging.AddJsonConsole(o => o.IncludeScopes = true)` + `ActivityTrackingOptions` (`TraceId | SpanId`).
- Source generator `[LoggerMessage]` para logs de alto volume.

## 8. Erros

- `app.UseExceptionHandler()` + `ProblemDetails`: loga uma vez, registra no `Activity.Current`, responde 500.
- AspNetCore instrumentation: `RecordException = true` nas opções para gravar a exceção no span.
- `error.type` = `ex.GetType().FullName`.

## 9. Convivência com o que já existe

- `prometheus-net`: mantenha ou use o exporter Prometheus do OTel (`OpenTelemetry.Exporter.Prometheus.AspNetCore`) — não exponha as mesmas métricas duas vezes.
- Application Insights clássico vs distro `Azure.Monitor.OpenTelemetry.AspNetCore`: veja `backends/azure-monitor.md`.
- `Datadog.Trace`/NewRelic: não instrumente as mesmas bibliotecas com dois agentes.

## 10. Desligar com segurança

O host genérico faz `Dispose` dos providers no shutdown (flush). Em apps de console/jobs sem host: `using var tracerProvider = Sdk.CreateTracerProviderBuilder()…Build();` e `ForceFlush()` antes de sair.

## 11. Testes

```csharp
var exported = new List<Activity>();
using var tp = Sdk.CreateTracerProviderBuilder()
    .AddSource("Checkout").AddInMemoryExporter(exported).Build();

await service.AuthorizeAsync(order);
Assert.Equal("checkout.payment.authorize", exported.Single().DisplayName);
```

Métricas: `AddInMemoryExporter(List<Metric>)` + `ForceFlush()`; ou `MetricCollector<T>` (`Microsoft.Extensions.Diagnostics.Testing`).

## 12. Armadilhas

- `StartActivity` retorna **null** se a fonte não foi registrada com `AddSource` — use `?.` e confira o nome.
- `Meter` próprio não coletado sem `AddMeter("Checkout")`.
- Nomes: `Activity.DisplayName` é o nome do span; `OperationName` é o nome original.
- `HttpClient` criado com `new` repetidamente: use `IHttpClientFactory` (e a instrumentação cobre ambos).

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317 dotnet run
```

Alternativa rápida: Aspire Dashboard (`mcr.microsoft.com/dotnet/aspire-dashboard`) recebe OTLP e mostra traces, métricas e logs; ou a stack local (`docker-compose.observability.yaml`).
