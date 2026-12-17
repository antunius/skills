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

**Com Micrometer** (Spring Boot/Actuator, Quarkus, Micronaut): nomes em minúsculas com ponto e **sem sufixo** — o registry Prometheus acrescenta `_total`, `_seconds`, `_count`, `_sum`, `_max`. Crie cada métrica **uma vez** (campo ou bean), com todas as chaves de tag:

```java
private final Counter ordersPix;
private final Timer paymentDuration;

CheckoutService(MeterRegistry registry) {
    ordersPix = Counter.builder("checkout.orders.created")
        .description("Pedidos criados").baseUnit("orders")
        .tag("checkout.payment.method", "pix")
        .register(registry);
    paymentDuration = Timer.builder("checkout.payment.duration")
        .publishPercentileHistogram()                         // sem isso: só count/sum/max (MET-10)
        .serviceLevelObjectives(Duration.ofMillis(300))       // bucket no limite do SLO
        .register(registry);
}
```

- Tag com valor dinâmico: `registry.counter("checkout.orders.created", "checkout.payment.method", method)` — mas **as mesmas chaves em todo lugar** (`MET-11`).
- `@Timed`/`@Counted` só funcionam com `TimedAspect`/`CountedAspect` registrados como bean (Spring Boot 3.2+ registra com `management.observations.annotations.enabled=true`); use `@Timed(value = "…", histogram = true)`.
- Histograma por propriedade, sem mexer no código: `management.metrics.distribution.percentiles-histogram.checkout.payment.duration=true` (vale por prefixo) e `management.metrics.distribution.slo.checkout.payment.duration=300ms`.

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

**Micrometer** — `SimpleMeterRegistry` (sem Spring) ou `@AutoConfigureObservability` + `MeterRegistry` injetado (com `@SpringBootTest`):

```java
@Test
void createOrderCountsByMethod() {
    var registry = new SimpleMeterRegistry();
    var service = new CheckoutService(registry);
    service.createOrder(pixOrder);
    assertThat(registry.get("checkout.orders.created")
        .tag("checkout.payment.method", "pix").counter().count()).isEqualTo(1.0);
    assertThat(registry.get("checkout.payment.duration").timer().count()).isEqualTo(1);
}

@Test
void failedPaymentIsRecordedWithError() {                     // teste também o caminho de erro
    var registry = new SimpleMeterRegistry();
    assertThrows(PaymentException.class, () -> new CheckoutService(registry).createOrder(declinedOrder));
    assertThat(registry.get("checkout.payment.duration").tag("error.type", "PaymentException")
        .timer().count()).isEqualTo(1);
}
```

`registry.get(...)` lança `MeterNotFoundException` dizendo o que não bateu (nome ou tag). Em `@SpringBootTest` o `MeterRegistry` em memória funciona, mas a **exportação** fica desligada (sem `/actuator/prometheus`); para testar o endpoint, use `@AutoConfigureObservability` (confira o nome da anotação na sua versão do Spring Boot).

## 12. Armadilhas

- Dois agents na mesma JVM, ou agent + Micrometer Tracing exportando os mesmos spans.
- `-javaagent` no lugar errado (depois do `-jar`): precisa vir antes.
- Imagem nativa (GraalVM): agent não funciona → starter.
- `http.route` ausente em rotas registradas por filtros/servlets próprios.
- Atualizações de major do agent (2.x → 3.x) mudam nomes de propriedades e padrões — leia as notas de migração.
- **Micrometer:** `Timer` sem `publishPercentileHistogram` (só count/sum/max, `MET-10`); mesma métrica com chaves de tag diferentes (`MET-11` — o registry Prometheus descarta o registro que chega depois e loga um aviso); `@Timed` sem `TimedAspect` (não mede nada, sem erro); métrica criada dentro do método (só aparece após a 1ª chamada e recria o builder a cada chamada); `MeterFilter.deny()`/`management.metrics.enable.<prefixo>=false` escondendo a métrica; actuator sem `prometheus` em `management.endpoints.web.exposure.include`.

## 13. Verificar localmente

```bash
OTEL_TRACES_EXPORTER=logging OTEL_METRICS_EXPORTER=logging OTEL_LOGS_EXPORTER=logging \
  java -javaagent:./opentelemetry-javaagent.jar -jar app.jar
# ou aponte para a stack local (docker-compose.observability.yaml) e confira no Grafana
```

(O nome do exporter de console no agent pode ser `logging` ou `console` conforme a versão — confira.)

### Verificar uma métrica (Micrometer + Actuator)

Os seis passos do checklist de `metrics.md` §12, com os comandos do Spring. Pré-requisito: `management.endpoints.web.exposure.include=health,metrics,prometheus` (e `micrometer-registry-prometheus` no classpath para o passo 2).

```bash
# 1. Existe? (lista de nomes e detalhe com tags vistas)
curl -s localhost:8080/actuator/metrics | jq -r '.names[]' | grep checkout
curl -s localhost:8080/actuator/metrics/checkout.orders.created | jq
#   measurements: COUNT/TOTAL_TIME/MAX · availableTags: chaves e valores vistos até agora
curl -s 'localhost:8080/actuator/metrics/checkout.orders.created?tag=checkout.payment.method:pix' | jq

# 2–4. Formato que o Prometheus vai coletar: nome final, TYPE, buckets e labels
curl -s localhost:8080/actuator/prometheus | grep -E '^(# TYPE )?checkout_'
#   # TYPE checkout_orders_created_total counter
#   checkout_orders_created_total{application="checkout",checkout_payment_method="pix"} 3.0
#   checkout_payment_duration_seconds_bucket{le="0.3",…}   ← sem _bucket = MET-10

# 5. O valor anda? exercite e compare
before=$(curl -s localhost:8080/actuator/prometheus | grep '^checkout_orders_created_total{' | awk '{s+=$2} END {print s}')
curl -s -X POST localhost:8080/orders -d @pedido-pix.json -H 'content-type: application/json' >/dev/null
after=$(curl -s localhost:8080/actuator/prometheus | grep '^checkout_orders_created_total{' | awk '{s+=$2} END {print s}')
echo "antes=$before depois=$after"
```

```promql
# 6. Chega no backend e dentro do orçamento?
up{job="checkout"}
sum by (checkout_payment_method) (rate(checkout_orders_created_total[5m]))
histogram_quantile(0.99, sum by (le) (rate(checkout_payment_duration_seconds_bucket[5m])))
count({__name__=~"checkout_.*"})
```

Se a métrica não aparece no passo 1: aspecto do `@Timed` ausente, código ainda não executado (métrica criada sob demanda), `MeterFilter` negando, ou classe instanciada fora do Spring com outro `MeterRegistry`. Aparece no passo 1 mas some no 2: tags inconsistentes (`MET-11` — procure "same set of tag keys" no log) ou filtro só no registry Prometheus. Rode também `python scripts/lint_metrics.py --scan src/` — reconhece Micrometer e lê `application*.yml|properties` para o histograma.

Com **OTLP** (`micrometer-registry-otlp`) em vez de Prometheus: verifique no Collector (exporter `debug`) ou na stack local, não no `/actuator/prometheus`.
