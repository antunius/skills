# Swift (iOS)

Focus applications: SwiftUI/UIKit with `URLSession`. General rules (crash-free, privacy, consent, cost): `frontend-mobile.md`.

## 0. Header

- **Checked in:** 2026-11, against the `opentelemetry-swift` documentation.
- **Versions:** `opentelemetry-swift` (Swift Package Manager) — the traces API is usable; metrics, logs and mobile instrumentations are still evolving. Crash reporting is **not** OTel's strong point on iOS: combine it with a dedicated tool. Check the repository for the current version.
- **Docs:** https://opentelemetry.io/docs/languages/swift/ · https://github.com/open-telemetry/opentelemetry-swift

## 1. Detect

- **Manifests:** `Package.swift`, `Package.resolved`, `Podfile`, `*.xcodeproj`.
- **Existing instrumentation:** `OpenTelemetryApi`/`OpenTelemetrySdk`, `FirebaseCrashlytics`, `Sentry`, `Datadog*`, `NewRelic`, `Embrace`, MetricKit (`MXMetricManager`).
- **Points:** screens/routes (SwiftUI `NavigationStack`, view controllers), `URLSession`/Alamofire calls, local writes (Core Data), deep links, push notifications.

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
        shouldInjectTracingHeaders: { request in request.url?.host == "api.example.com" }   // own APIs only
    ))
}
```

(Type and initializer names may change between versions — check the examples in the repository.)

## 3. Resource attributes

The app's `service.name`, `service.version` (app version), `os.name`/`os.version`, `device.model.identifier` — limited. Never user IDs in the resource.

## 4. Auto-instrumentation

| Type | How |
|---|---|
| Network | `URLSessionInstrumentation` (spans + `traceparent` with a host filter) |
| Hangs, startup time, consumption | **MetricKit** (`MXMetricManager`): daily reports and hang/crash diagnostics — convert to metrics/events |
| Crashes | dedicated tool (Crashlytics, Sentry, PLCrashReporter/KSCrash) with **dSYM upload** |
| Screens | manual spans/events per screen (template of the screen name, not data) |

## 5. Metrics

- **Crash-free sessions** and **startup time** (cold/warm): through the crash tool and MetricKit.
- Custom metrics: the `opentelemetry-swift` metrics SDK exists but is evolving — evaluate it; a stable alternative is sending events and aggregating in the backend.
- Limited attributes: app version, iOS version, device type, screen (template).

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

**Context in async/await:** automatic propagation of the active span between `Task`s depends on the configured context manager — check the support in your version; when in doubt, pass the parent span explicitly (`setParent`).

## 7. Logs

`os.Logger` for local diagnosis; for telemetry, structured events (constant message + attributes) sent in batches. No PII.

## 8. Errors

- `error.type` = error type (`String(describing: type(of: error))`) or domain code; never `localizedDescription`.
- Network errors (`URLError.notConnectedToInternet`, `.timedOut`) with fixed values (`network`, `timeout`).

## 9. Coexistence

If Crashlytics/Sentry/Datadog are already in the app, keep them and use OTel for network/journey traces (or the vendor's SDK in OTel mode). Do not instrument `URLSession` with two SDKs.

## 10. Offline and sending

- **Disk buffer** for events without a network (`opentelemetry-swift` has persistence decorators — check) with a size and age limit.
- Batched sending; respect data/battery saver mode.
- Flush when going to the background (`scenePhase == .background`).

## 11. Tests

The SDK's `InMemoryExporter` in unit tests; UI test checking that requests to third parties do **not** carry `traceparent`.

## 12. Pitfalls

- No **dSYM** upload in the build → unreadable crashes.
- `shouldInjectTracingHeaders` allowed for every host.
- Telemetry before consent (`frontend-mobile.md`).
- Using screen text or the user's name as an attribute.

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

Point the exporter to the local Collector (through the machine's IP in the simulator), go through the journey and check the trace from the app to the backend in Grafana.
