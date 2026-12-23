# Kotlin (Android)

Focus applications: Jetpack Compose/Views with OkHttp/Retrofit. General rules (crash-free, ANR, privacy, consent): `frontend-mobile.md`. Kotlin on the server (JVM): `java-kotlin.md`.

## 0. Header

- **Checked in:** 2026-11, against the `opentelemetry-android` documentation.
- **Versions:** `io.opentelemetry.android` (OpenTelemetry Android) — the initialization API (`OpenTelemetryRum`) and instrumentation modules still change between versions. Check the README/CHANGELOG before writing code.
- **Docs:** https://opentelemetry.io/docs/platforms/android/ · https://github.com/open-telemetry/opentelemetry-android

## 1. Detect

- **Manifests:** `build.gradle(.kts)` with `com.android.application`, `settings.gradle`, `libs.versions.toml`.
- **Existing instrumentation:** `io.opentelemetry.android`, Firebase Crashlytics/Performance, `io.sentry`, `com.datadoghq`, New Relic, Embrace.
- **Points:** `Activity`/`Fragment`/Compose navigation destinations, OkHttp/Retrofit, Room, WorkManager (jobs), FCM.

## 2. Setup

```kotlin
// Application.onCreate — illustrative form; the exact names change between versions
class CheckoutApp : Application() {
    lateinit var rum: OpenTelemetryRum

    override fun onCreate() {
        super.onCreate()
        val config = OtelRumConfig()
            .setGlobalAttributes(Attributes.of(
                stringKey("service.version"), BuildConfig.VERSION_NAME,
                stringKey("deployment.environment.name"), BuildConfig.BUILD_TYPE))
        rum = OpenTelemetryRum.builder(this, config)
            // OTLP/HTTP exporter to a dedicated, write-only public endpoint
            .build()
    }
}
```

The library provides, depending on the modules included: **crash** detection, **ANR**, Activity/Fragment lifecycle, slow/frozen rendering, startup time and **disk buffering**.

## 3. Resource attributes

The app's `service.name`, `service.version` (`VERSION_NAME`), `os.version`, `device.model.name` — limited. Never user IDs in the resource.

## 4. Auto-instrumentation

| Type | How | Note |
|---|---|---|
| Crash | OpenTelemetry Android crash module or Crashlytics/Sentry | **R8/ProGuard mapping** uploaded in the build |
| ANR | ANR module | app frozen > 5 s |
| Network | OkHttp instrumentation (OTel Java `okhttp-3.0` library, through bytecode/plugin or interceptor) | propagate `traceparent` **only** to your own APIs |
| Screens | Activity/Fragment lifecycle; Compose: span per navigation destination | screen name as a template |
| Jank | slow/frozen rendering; `JankStats` (AndroidX) | |

## 5. Metrics

- **Crash-free sessions**, **ANR rate**, **startup time**, **slow/frozen frames** per app version.
- Limited attributes: app version, Android version (API level), device class, screen.
- Custom metrics with the OTel API (`meter.histogramBuilder(...).setUnit("s")...`, as in `java-kotlin.md`) when the module supports it; otherwise, events aggregated in the backend.

## 6. Traces

```kotlin
val tracer = rum.openTelemetry.getTracer("checkout")

suspend fun buy(cart: Cart) {
    val span = tracer.spanBuilder("checkout.buy").startSpan()
    try {
        span.makeCurrent().use {
            span.setAttribute("checkout.cart.items_count", cart.items.size.toLong())
            withContext(Context.current().asContextElement()) {   // opentelemetry-extension-kotlin
                api.createOrder(cart)
            }
        }
    } catch (e: Exception) {
        span.recordException(e)
        span.setStatus(StatusCode.ERROR)
        throw e
    } finally {
        span.end()
    }
}
```

**Coroutines:** the OTel context does not cross a dispatcher switch by itself — use `Context.current().asContextElement()`.

## 7. Logs

`Log`/Timber for local diagnosis; telemetry as structured events (constant message + attributes), without PII.

## 8. Errors

- `error.type` = `e::class.qualifiedName`; network errors with fixed values (`network`, `timeout`).
- `Thread.setDefaultUncaughtExceptionHandler` is used by the crash module — do not replace it without chaining the previous one.

## 9. Coexistence

Crashlytics + OTel: possible (crashes through Crashlytics, traces through OTel), but **chain** the exception handlers. Do not instrument OkHttp with two SDKs.

## 10. Offline and sending

Disk buffer (disk buffering module) with a size and age limit; batched sending; WorkManager to resend; respect data/battery saver.

## 11. Tests

`InMemorySpanExporter` (opentelemetry-sdk-testing) in unit/instrumented tests; check that calls to third parties do not carry `traceparent`.

## 12. Pitfalls

- Release build without uploading the **mapping** → obfuscated stack traces.
- OkHttp interceptor propagating to every host.
- Initializing telemetry before consent.
- Spans per Compose recomposition (cardinality and volume) — instrument navigation and actions, not compositions.

## 13. Verify locally

For one specific metric, follow the six steps in `metrics.md` §12 (exists → name/type/unit → distribution → tags → value moves → reaches the backend); the commands below cover steps 1–5.

In the emulator, point the exporter to `http://10.0.2.2:4318` (local Collector on the host machine), go through the journey and check the trace from the app to the backend in Grafana.
