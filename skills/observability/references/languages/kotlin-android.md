# Kotlin (Android)

Aplicações foco: Jetpack Compose/Views com OkHttp/Retrofit. Regras gerais (crash-free, ANR, privacidade, consentimento): `frontend-mobile.md`. Kotlin no servidor (JVM): `java-kotlin.md`.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra a documentação do `opentelemetry-android`.
- **Versões:** `io.opentelemetry.android` (OpenTelemetry Android) — API de inicialização (`OpenTelemetryRum`) e módulos de instrumentação ainda mudam entre versões. Confira o README/CHANGELOG antes de escrever código.
- **Docs:** https://opentelemetry.io/docs/platforms/android/ · https://github.com/open-telemetry/opentelemetry-android

## 1. Detectar

- **Manifestos:** `build.gradle(.kts)` com `com.android.application`, `settings.gradle`, `libs.versions.toml`.
- **Instrumentação existente:** `io.opentelemetry.android`, Firebase Crashlytics/Performance, `io.sentry`, `com.datadoghq`, New Relic, Embrace.
- **Pontos:** `Activity`/`Fragment`/destinos de navegação Compose, OkHttp/Retrofit, Room, WorkManager (jobs), FCM.

## 2. Setup

```kotlin
// Application.onCreate — forma ilustrativa; os nomes exatos mudam entre versões
class CheckoutApp : Application() {
    lateinit var rum: OpenTelemetryRum

    override fun onCreate() {
        super.onCreate()
        val config = OtelRumConfig()
            .setGlobalAttributes(Attributes.of(
                stringKey("service.version"), BuildConfig.VERSION_NAME,
                stringKey("deployment.environment.name"), BuildConfig.BUILD_TYPE))
        rum = OpenTelemetryRum.builder(this, config)
            // exporter OTLP/HTTP para um endpoint público dedicado, só escrita
            .build()
    }
}
```

A biblioteca traz, conforme os módulos incluídos: detecção de **crash**, **ANR**, ciclo de vida de Activity/Fragment, renderização lenta/congelada, tempo de abertura e **buffer em disco**.

## 3. Resource attributes

`service.name` do app, `service.version` (`VERSION_NAME`), `os.version`, `device.model.name` — limitados. Nunca IDs de usuário em resource.

## 4. Auto-instrumentação

| Tipo | Como | Observação |
|---|---|---|
| Crash | módulo de crash do OpenTelemetry Android ou Crashlytics/Sentry | **mapping do R8/ProGuard** enviado no build |
| ANR | módulo de ANR | app travado > 5 s |
| Rede | instrumentação OkHttp (biblioteca `okhttp-3.0` do OTel Java, por bytecode/plugin ou interceptor) | propague `traceparent` **só** para as próprias APIs |
| Telas | ciclo de vida de Activity/Fragment; Compose: span por destino de navegação | nome da tela como template |
| Jank | renderização lenta/congelada; `JankStats` (AndroidX) | |

## 5. Métricas

- **Sessões sem crash**, **ANR rate**, **tempo de abertura**, **frames lentos/congelados** por versão do app.
- Atributos limitados: versão do app, versão do Android (API level), classe do dispositivo, tela.
- Métricas próprias com a API OTel (`meter.histogramBuilder(...).setUnit("s")...`, como em `java-kotlin.md`) quando o módulo suportar; senão, eventos agregados no backend.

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

**Coroutines:** o contexto OTel não atravessa troca de dispatcher sozinho — use `Context.current().asContextElement()`.

## 7. Logs

`Log`/Timber para diagnóstico local; telemetria como eventos estruturados (mensagem constante + atributos), sem PII.

## 8. Erros

- `error.type` = `e::class.qualifiedName`; erros de rede com valores fixos (`network`, `timeout`).
- `Thread.setDefaultUncaughtExceptionHandler` é usado pelo módulo de crash — não substitua sem encadear o anterior.

## 9. Convivência

Crashlytics + OTel: possível (crash pela Crashlytics, traces pelo OTel), mas **encadeie** os handlers de exceção. Não instrumente OkHttp com dois SDKs.

## 10. Offline e envio

Buffer em disco (módulo de disk buffering) com limite de tamanho e idade; envio em lote; WorkManager para reenviar; respeite economia de dados/bateria.

## 11. Testes

`InMemorySpanExporter` (opentelemetry-sdk-testing) em testes unitários/instrumentados; verifique que chamadas a terceiros não levam `traceparent`.

## 12. Armadilhas

- Build release sem upload do **mapping** → stack traces ofuscados.
- Interceptor OkHttp propagando para todos os hosts.
- Inicializar a telemetria antes do consentimento.
- Spans por recomposição do Compose (cardinalidade e volume) — instrumente navegação e ações, não composições.

## 13. Verificar localmente

Para uma métrica específica, siga os seis passos de `metrics.md` §12 (existe → nome/tipo/unidade → distribuição → tags → valor anda → chega no backend); os comandos abaixo cobrem os passos 1–5.

No emulador, aponte o exporter para `http://10.0.2.2:4318` (Collector local na máquina host), percorra a jornada e confira o trace do app ao backend no Grafana.
