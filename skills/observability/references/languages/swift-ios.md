# Swift (iOS)

Aplicações foco: SwiftUI/UIKit com `URLSession`. Regras gerais (crash-free, privacidade, consentimento, custo): `frontend-mobile.md`.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra a documentação do `opentelemetry-swift`.
- **Versões:** `opentelemetry-swift` (Swift Package Manager) — API de traces utilizável; métricas, logs e instrumentações de mobile ainda evoluem. Crash reporting **não** é o ponto forte do OTel em iOS: combine com uma ferramenta dedicada. Confira o repositório para a versão atual.
- **Docs:** https://opentelemetry.io/docs/languages/swift/ · https://github.com/open-telemetry/opentelemetry-swift

## 1. Detectar

- **Manifestos:** `Package.swift`, `Package.resolved`, `Podfile`, `*.xcodeproj`.
- **Instrumentação existente:** `OpenTelemetryApi`/`OpenTelemetrySdk`, `FirebaseCrashlytics`, `Sentry`, `Datadog*`, `NewRelic`, `Embrace`, MetricKit (`MXMetricManager`).
- **Pontos:** telas/rotas (SwiftUI `NavigationStack`, view controllers), chamadas `URLSession`/Alamofire, gravações locais (Core Data), deep links, push notifications.

## 2. Setup

```swift
import OpenTelemetryApi
import OpenTelemetrySdk
import OpenTelemetryProtocolExporterHttp
import URLSessionInstrumentation

func setupTelemetry() {
    let resource = Resource(attributes: [
        "service.name": .string("checkout-ios"),
        "service.version": .string(Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "unknown"),
        "deployment.environment.name": .string("production"),
    ])
    let exporter = OtlpHttpTraceExporter(endpoint: URL(string: "https://otel-rum.example.com/v1/traces")!)
    let provider = TracerProviderBuilder()
        .add(spanProcessor: BatchSpanProcessor(spanExporter: exporter))
        .with(resource: resource)
        .build()
    OpenTelemetry.registerTracerProvider(tracerProvider: provider)

    _ = URLSessionInstrumentation(configuration: URLSessionInstrumentationConfiguration(
        shouldInjectTracingHeaders: { request in request.url?.host == "api.example.com" }   // só APIs próprias
    ))
}
```

(Nomes de tipos e inicializadores podem mudar entre versões — confira os exemplos do repositório.)

## 3. Resource attributes

`service.name` do app, `service.version` (versão do app), `os.name`/`os.version`, `device.model.identifier` — limitados. Nunca IDs de usuário em resource.

## 4. Auto-instrumentação

| Tipo | Como |
|---|---|
| Rede | `URLSessionInstrumentation` (spans + `traceparent` com filtro de host) |
| Hangs, tempo de abertura, consumo | **MetricKit** (`MXMetricManager`): relatórios diários e diagnósticos de hang/crash — converta em métricas/eventos |
| Crashes | ferramenta dedicada (Crashlytics, Sentry, PLCrashReporter/KSCrash) com **upload de dSYM** |
| Telas | spans/eventos manuais por tela (template do nome da tela, não dados) |

## 5. Métricas

- **Sessões sem crash** e **tempo de abertura** (a frio/a quente): via ferramenta de crash e MetricKit.
- Métricas próprias: o SDK de métricas do `opentelemetry-swift` existe mas evolui — avalie; alternativa estável é enviar eventos e agregar no backend.
- Atributos limitados: versão do app, versão do iOS, tipo de dispositivo, tela (template).

## 6. Traces

```swift
let tracer = OpenTelemetry.instance.tracerProvider.get(instrumentationName: "checkout", instrumentationVersion: nil)

func buy(cart: Cart) async throws {
    let span = tracer.spanBuilder(spanName: "checkout.buy").setActive(true).startSpan()
    defer { span.end() }
    span.setAttribute(key: "checkout.cart.items_count", value: cart.items.count)
    do {
        try await api.createOrder(cart)
    } catch {
        span.status = .error(description: String(describing: type(of: error)))
        throw error
    }
}
```

**Contexto em async/await:** a propagação automática de span ativo entre `Task`s depende do context manager configurado — confira o suporte da versão; na dúvida, passe o span pai explicitamente (`setParent`).

## 7. Logs

`os.Logger` para diagnóstico local; para telemetria, eventos estruturados (mensagem constante + atributos) enviados em lote. Nada de PII.

## 8. Erros

- `error.type` = tipo do erro (`String(describing: type(of: error))`) ou código de domínio; nunca `localizedDescription`.
- Erros de rede (`URLError.notConnectedToInternet`, `.timedOut`) com valores fixos (`network`, `timeout`).

## 9. Convivência

Se Crashlytics/Sentry/Datadog já estão no app, mantenha e use o OTel para traces de rede/jornada (ou o SDK do fornecedor em modo OTel). Não instrumente `URLSession` com dois SDKs.

## 10. Offline e envio

- **Buffer em disco** para eventos sem rede (o `opentelemetry-swift` tem decorators de persistência — confira) com limite de tamanho e idade.
- Envio em lote; respeite modo de economia de dados/bateria.
- Flush ao ir para background (`scenePhase == .background`).

## 11. Testes

`InMemoryExporter` do SDK em testes unitários; teste de UI verificando que requisições para terceiros **não** levam `traceparent`.

## 12. Armadilhas

- Sem upload de **dSYM** no build → crashes ilegíveis.
- `shouldInjectTracingHeaders` liberado para todos os hosts.
- Telemetria antes do consentimento (`frontend-mobile.md`).
- Usar texto da tela ou nome do usuário como atributo.

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

Aponte o exporter para o Collector local (via IP da máquina no simulador), percorra a jornada e confira o trace do app ao backend no Grafana.
