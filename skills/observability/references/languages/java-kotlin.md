# Java e Kotlin (JVM)

Frameworks foco: Spring Boot, Quarkus, Micrometer.

## 0. Cabeçalho

- **Verificado em:** 2026-11, contra opentelemetry.io/docs/zero-code/java e o blog do projeto.
- **Versões:** Java agent **2.x** (a 3.0 foi anunciada para out/2026 — confira se já saiu e as mudanças de configuração); SDK/API 1.x. Versões anteriores à 2.26.1 têm CVE na instrumentação RMI — atualize. Spring Boot 4 traz `spring-boot-starter-opentelemetry` próprio (confira a estabilidade). Confira os números no Maven Central.
- **Docs:** https://opentelemetry.io/docs/zero-code/java/agent/ · https://opentelemetry.io/docs/zero-code/java/spring-boot-starter/ · https://opentelemetry.io/docs/languages/java/

## 1. Detectar

- **Manifestos:** `pom.xml`, `build.gradle(.kts)`.
- **Instrumentação existente:** `io.opentelemetry`, `micrometer-*` (`micrometer-registry-prometheus`, `micrometer-tracing-bridge-otel/brave`), `spring-boot-starter-actuator`, `dd-java-agent`, `newrelic`, `elastic-apm-agent`, `sentry`. Procure `-javaagent:` em Dockerfile, scripts e `JAVA_TOOL_OPTIONS`.
- **Entradas:** `@RestController`/`@GetMapping`/`@PostMapping`, `RouterFunction`, JAX-RS `@Path` (Quarkus), `@KafkaListener`, `@RabbitListener`, `@SqsListener`, `@JmsListener`, `@Scheduled`, Quartz, gRPC `BindableService`.
- **Saídas:** `RestTemplate`, `RestClient`, `WebClient`, `HttpClient` (JDK), OkHttp, Feign; JDBC/JPA/Hibernate, R2DBC, Lettuce/Jedis, Mongo; `KafkaTemplate`, `RabbitTemplate`; AWS SDK; SDKs de LLM (Spring AI, LangChain4j).

## 2. Setup

**Java agent (padrão recomendado):**

```bash
curl -L -o opentelemetry-javaagent.jar \
  https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases/latest/download/opentelemetry-javaagent.jar
# fixe a versão em produção (baixe uma release específica)

export OTEL_SERVICE_NAME=checkout
export OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=production,service.version=1.42.0
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318      # agent usa http/protobuf por padrão
java -javaagent:./opentelemetry-javaagent.jar -jar app.jar
```

O agent instrumenta HTTP, JDBC, Kafka, executors, logs (Logback/Log4j) e exporta traces, métricas e logs por OTLP.

**Spring Boot starter** (`io.opentelemetry.instrumentation:opentelemetry-spring-boot-starter`, via BOM): para **imagens nativas** (GraalVM), onde o agent não funciona, ou quando não se pode usar `-javaagent`. Cobre menos bibliotecas que o agent.

**Spring Boot com Micrometer** (Actuator): se o projeto já usa Micrometer, veja a seção 9.

## 3. Resource attributes

Por variável (`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`) ou propriedades de sistema (`-Dotel.service.name=…`). `service.version`: injete no build (variável de ambiente no container).

## 4. Auto-instrumentação

| Tipo | Coberto pelo agent | Observação |
|---|---|---|
| Servidor HTTP | Spring MVC/WebFlux, Servlet, JAX-RS, Vert.x, Netty | `http.route` do template do controller |
| Cliente HTTP | RestTemplate, RestClient, WebClient, JDK HttpClient, OkHttp, Apache | propaga para todo destino — restrinja (seção 6) |
| Banco | JDBC, R2DBC, Hibernate, Mongo, Lettuce, Jedis | query parametrizada |
| Fila | Kafka (clients, Spring Kafka), RabbitMQ, JMS, SQS | propagação pelos headers incluída |
| Executors / async | `ExecutorService`, `CompletableFuture`, virtual threads, Reactor, coroutines Kotlin | contexto propagado |
| Logs | Logback, Log4j2 | MDC com `trace_id`/`span_id` + export OTLP |
| `@Scheduled` | sim | span por execução |

## 5. Métricas

Com o agent, use a API via `GlobalOpenTelemetry` (o agent registra a implementação):

```java
Meter meter = GlobalOpenTelemetry.getMeter("checkout");

List<Double> secondsBuckets = List.of(0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0);
DoubleHistogram paymentDuration = meter.histogramBuilder("checkout.payment.duration")
    .setUnit("s").setDescription("Tempo para autorizar o pagamento")
    .setExplicitBucketBoundariesAdvice(secondsBuckets)
    .build();
LongCounter ordersCreated = meter.counterBuilder("checkout.orders.created").setUnit("{order}").build();
meter.gaugeBuilder("checkout.pool.connections.used").setUnit("{connection}").ofLongs()
    .buildWithCallback(m -> m.record(pool.getActiveConnections()));

ordersCreated.add(1, Attributes.of(AttributeKey.stringKey("checkout.payment.method"), "pix"));
```

Kotlin: mesma API (`meter.counterBuilder(...).build()`).

**Views e temporality** com agent: propriedades `otel.instrumentation.*`, `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE`; buckets das métricas HTTP do agent já seguem a semconv. Views customizadas: extensão do agent ou SDK manual (confira a documentação de "extensions").

## 6. Traces

```java
Tracer tracer = GlobalOpenTelemetry.getTracer("checkout");

public Authorization authorize(Order order) {
    Span span = tracer.spanBuilder("checkout.payment.authorize").startSpan();
    try (Scope scope = span.makeCurrent()) {
        span.setAttribute("order.id", order.id());
        return gateway.authorize(order);
    } catch (GatewayTimeoutException e) {
        span.recordException(e);
        span.setStatus(StatusCode.ERROR, "gateway timeout");
        throw e;
    } finally {
        span.end();
    }
}
```

Atalho com o agent (`opentelemetry-instrumentation-annotations`):

```java
@WithSpan("checkout.payment.authorize")
public Authorization authorize(@SpanAttribute("order.id") String orderId) { … }
```

**Propagação manual** (biblioteca não instrumentada):

```java
TextMapPropagator p = GlobalOpenTelemetry.getPropagators().getTextMapPropagator();
p.inject(Context.current(), headers, (carrier, key, value) -> carrier.put(key, value));
Context remote = p.extract(Context.current(), headers, mapGetter);
Span span = tracer.spanBuilder("process orders").setSpanKind(SpanKind.CONSUMER)
    .addLink(Span.fromContext(remote).getSpanContext()).startSpan();
```

**Contexto assíncrono:** o agent cobre executors, `CompletableFuture`, Reactor e virtual threads. Sem agent: `Context.taskWrapping(executor)`. **Kotlin coroutines:** sem agent, `withContext(Context.current().asContextElement())` (`opentelemetry-extension-kotlin`).

**Restringir propagação a domínios internos:** o agent injeta em todo cliente HTTP; para terceiros, remova os headers num interceptor do cliente usado para APIs externas ou use um propagator customizado via extensão.

## 7. Logs

- O agent injeta `trace_id`, `span_id`, `trace_flags` no **MDC** (Logback/Log4j2) e exporta logs por OTLP (`OTEL_LOGS_EXPORTER=otlp`; defina `none` se usar stdout + `filelog`).
- JSON: Spring Boot 3.4+ tem logging estruturado nativo (`logging.structured.format.console=ecs` ou `logstash`); ou `logstash-logback-encoder`.

```java
log.atError().setMessage("payment failed")
   .addKeyValue("order.id", order.id()).addKeyValue("error.type", "timeout").log();   // SLF4J 2
```

## 8. Erros

- Spring: `@RestControllerAdvice` com `@ExceptionHandler` — loga uma vez, registra no span atual (`Span.current().recordException(e)`), responde. O agent já marca 5xx.
- `error.type` = `e.getClass().getName()`.
- Handler global: `Thread.setDefaultUncaughtExceptionHandler`.

## 9. Convivência com o que já existe

- **Micrometer + Actuator já em uso:** mantenha. Opções: (a) agent para traces/logs e Micrometer para métricas, exportando por `micrometer-registry-otlp` ou Prometheus; (b) Micrometer Tracing com `micrometer-tracing-bridge-otel`. **Não** ative o agent e o Micrometer Tracing exportando os mesmos spans (traces duplicados). Ao avaliar, confira a ponte Micrometer do agent (`otel.instrumentation.micrometer.enabled`) na versão usada.
- Nomes Micrometer (`http.server.requests`) diferem da semconv (`http.server.request.duration`): mantenha o padrão existente; não renomeie sem migração.
- `dd-java-agent`/`newrelic`: **nunca dois agents** na mesma JVM.

## 10. Desligar com segurança

O agent faz flush no shutdown da JVM. SDK manual: `openTelemetrySdk.close()` num shutdown hook. Jobs curtos (`main` que termina): garanta o `close()`/`forceFlush()`.

## 11. Testes

```java
@RegisterExtension
static final OpenTelemetryExtension otel = OpenTelemetryExtension.create();   // opentelemetry-sdk-testing

@Test
void authorizeCreatesSpan() {
    var service = new PaymentService(otel.getOpenTelemetry().getTracer("test"));
    service.authorize(order);
    assertThat(otel.getSpans()).singleElement()
        .satisfies(s -> assertThat(s.getName()).isEqualTo("checkout.payment.authorize"));
    // otel.getMetrics() para métricas
}
```

Injete `Tracer`/`Meter` (em vez de `GlobalOpenTelemetry` estático) nas classes que quer testar.

## 12. Armadilhas

- Dois agents na mesma JVM, ou agent + Micrometer Tracing exportando os mesmos spans.
- `-javaagent` no lugar errado (depois do `-jar`): precisa vir antes.
- Imagem nativa (GraalVM): agent não funciona → starter.
- `http.route` ausente em rotas registradas por filtros/servlets próprios.
- Atualizações de major do agent (2.x → 3.x) mudam nomes de propriedades e padrões — leia as notas de migração.

## 13. Verificar localmente

```bash
OTEL_TRACES_EXPORTER=logging OTEL_METRICS_EXPORTER=logging OTEL_LOGS_EXPORTER=logging \
  java -javaagent:./opentelemetry-javaagent.jar -jar app.jar
# ou aponte para a stack local (docker-compose.observability.yaml) e confira no Grafana
```

(O nome do exporter de console no agent pode ser `logging` ou `console` conforme a versão — confira.)
