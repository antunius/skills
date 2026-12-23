# Java/Spring — implementação dos padrões

Base: Spring Boot 3.x, Java 17+. **Confira as versões no `pom.xml`/`build.gradle` antes de escrever**: nomes de propriedades e métodos de builder mudam entre minors (ex.: `RestTemplateBuilder.setConnectTimeout` foi depreciado no Boot 3.4 em favor de `connectTimeout`; o Boot 3.4 introduziu `spring.http.client.*`). Em dúvida, prefira configurar no código (estável) e consulte a documentação da versão.

## 1. Dependências

```xml
<dependency><groupId>io.github.resilience4j</groupId><artifactId>resilience4j-spring-boot3</artifactId></dependency>
<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-aop</artifactId></dependency>
<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-actuator</artifactId></dependency>
<!-- testes -->
<dependency><groupId>org.testcontainers</groupId><artifactId>toxiproxy</artifactId><scope>test</scope></dependency>
<dependency><groupId>org.wiremock.integrations.testcontainers</groupId><artifactId>wiremock-testcontainers-module</artifactId><scope>test</scope></dependency>
<!-- só no profile chaos -->
<dependency><groupId>de.codecentric</groupId><artifactId>chaos-monkey-spring-boot</artifactId></dependency>
```
Fixe versões pelo BOM do projeto ou pela última compatível no Maven Central. Sem o starter AOP, as anotações do Resilience4j **não fazem nada** (sem erro).

## 2. Timeouts por cliente

| Cliente | Onde | Default perigoso |
|---|---|---|
| `RestTemplate` / `RestClient` | request factory | `SimpleClientHttpRequestFactory` sem timeout = infinito |
| `WebClient` (Reactor Netty) | `HttpClient` | sem `responseTimeout` = espera para sempre |
| OpenFeign | `spring.cloud.openfeign.client.config.<cliente>` | read 60 s |
| HikariCP | `spring.datasource.hikari.connection-timeout` | 30 s para obter conexão |
| JDBC statement | `statement_timeout`/`query.timeout` | sem limite |
| Redis (Lettuce) | `spring.data.redis.timeout` | 60 s |
| Kafka producer | `max.block.ms`, `delivery.timeout.ms` | `send()` bloqueia até 60 s com broker fora |

```java
@Bean
RestClient freteClient(RestClient.Builder builder, @Value("${frete.url}") String url) {
    var http = HttpClient.newBuilder().connectTimeout(Duration.ofMillis(500)).build();
    var factory = new JdkClientHttpRequestFactory(http);
    factory.setReadTimeout(Duration.ofMillis(800));
    return builder.baseUrl(url).requestFactory(factory).build();
}

@Bean // RestTemplate (Boot 3.4+: connectTimeout/readTimeout; antes: setConnectTimeout/setReadTimeout)
RestTemplate pagamentoRestTemplate(RestTemplateBuilder b) {
    return b.connectTimeout(Duration.ofMillis(500)).readTimeout(Duration.ofSeconds(2)).build();
}

@Bean
WebClient estoqueWebClient(WebClient.Builder b) {
    var http = reactor.netty.http.client.HttpClient.create()
        .option(ChannelOption.CONNECT_TIMEOUT_MILLIS, 500)
        .responseTimeout(Duration.ofMillis(800));
    return b.clientConnector(new ReactorClientHttpConnector(http)).build();
}
```

```yaml
spring:
  cloud.openfeign.client.config:
    frete: { connect-timeout: 500, read-timeout: 800 }      # ms
  datasource:
    url: jdbc:postgresql://db:5432/app?options=-c%20statement_timeout=5000
    hikari: { connection-timeout: 2000, maximum-pool-size: 10 }
  transaction.default-timeout: 10                            # s
  data.redis: { timeout: 200ms, connect-timeout: 500ms }
  kafka.producer.properties:
    max.block.ms: 2000
    delivery.timeout.ms: 10000
    request.timeout.ms: 3000
```

## 3. Resilience4j

Configuração base comentada em `templates/resilience4j.application.yaml`. Uso:

```java
@Service
class FreteService {
    private final RestClient frete;

    @Retry(name = "frete")
    @CircuitBreaker(name = "frete", fallbackMethod = "freteEstimado")
    @Bulkhead(name = "frete")
    public Cotacao cotar(Pedido p) {
        return frete.post().uri("/cotacoes").body(p).retrieve().body(Cotacao.class);
    }

    // mesma assinatura + a exceção como último parâmetro; seja específico no tipo
    private Cotacao freteEstimado(Pedido p, CallNotPermittedException e) { return Cotacao.estimada(p); }
    private Cotacao freteEstimado(Pedido p, ResourceAccessException e)  { return Cotacao.estimada(p); }
}
```

Armadilhas:
- **Self-invocation:** chamar `this.cotar()` de outro método da mesma classe passa por fora do proxy — nenhum padrão é aplicado. Chame de outro bean.
- **Exceções:** `retry-exceptions` e `record-exceptions` explícitos (I/O, 5xx). `ignore-exceptions` para erros de negócio e 4xx (`HttpClientErrorException`), e `CallNotPermittedException` no retry.
- **4xx/5xx no RestClient:** `retrieve()` lança `HttpClientErrorException` (4xx) e `HttpServerErrorException` (5xx) — dá para separar por tipo na configuração.
- **TimeLimiter** só se aplica a métodos que retornam `CompletableFuture`/tipos reativos; não cancela I/O bloqueante. O timeout real fica no cliente (§2).
- **Métricas:** com Actuator + Micrometer, `resilience4j_circuitbreaker_state`, `resilience4j_circuitbreaker_calls_seconds`, `resilience4j_retry_calls_total`, `resilience4j_bulkhead_available_concurrent_calls`. Exponha `management.endpoints.web.exposure.include: health,prometheus,circuitbreakers`. Alertas: skill `observability`.

**Spring Retry** (se for o que o projeto usa): `@Retryable(retryFor = {ResourceAccessException.class}, noRetryFor = {HttpClientErrorException.class}, maxAttempts = 3, backoff = @Backoff(delay = 200, multiplier = 2, random = true))` + `@Recover`. `random = true` é o jitter.

## 4. Kafka (Spring Kafka)

**Error handler com DLT e backoff:**
```java
@Bean
DefaultErrorHandler errorHandler(KafkaTemplate<Object, Object> template) {
    var recoverer = new DeadLetterPublishingRecoverer(template);   // publica em <topic>-dlt (Spring Kafka 3.x)
    var backoff = new ExponentialBackOffWithMaxRetries(3);
    backoff.setInitialInterval(500); backoff.setMultiplier(2); backoff.setMaxInterval(5000);
    var handler = new DefaultErrorHandler(recoverer, backoff);
    handler.addNotRetryableExceptions(DeserializationException.class, ValidationException.class);
    return handler;
}
```
- Desserialização: `ErrorHandlingDeserializer` envolvendo o deserializer real, senão a poison pill trava o consumer em loop.
- Commit: deixe o container comitar depois do listener (`AckMode.BATCH`/`RECORD`, padrão) ou `MANUAL` com `ack.acknowledge()` **depois** do efeito comitado. `enable-auto-commit: true` comita por tempo, independente do efeito.
- Ordem: chave de partição = id do agregado (`kafkaTemplate.send(topic, pedidoId, evento)`).
- Producer: `acks=all` e `enable.idempotence=true` (padrão nos clientes Kafka 3.x) evitam duplicata **no broker** por retry do producer — não evitam duplicata no consumer.

**Idempotent consumer (inbox)** — modelo completo em `templates/patterns/inbox/`:
```java
@KafkaListener(topics = "pagamentos")
@Transactional
public void on(PagamentoAprovado e) {
    if (inbox.registrar(e.eventId()) == 0) return;   // insert ... on conflict do nothing; 0 = já processado
    contas.creditar(e.contaId(), e.valor());          // mesmo commit do registro
}
```

## 5. Outbox

Modelo em `templates/patterns/outbox/` (DDL + relay). Essência:
```java
@Transactional
public Pedido criar(NovoPedido cmd) {
    var pedido = pedidos.save(Pedido.de(cmd));
    outbox.save(OutboxEvent.of("pedido", pedido.getId(), "PedidoCriado", json(pedido)));
    return pedido;                                     // nenhum kafkaTemplate.send aqui
}
```
Relay: `@Scheduled` lendo `select … from outbox where published_at is null order by id limit 100 for update skip locked`, publica com a chave do agregado, marca `published_at`. Com várias instâncias, `skip locked` evita publicar em dobro (o consumidor continua precisando ser idempotente). Alternativas: Debezium (CDC) com o outbox event router; Spring Modulith (`spring-modulith-events-*`) que persiste o registro de publicação.

### 5.1 Saga (vários efeitos remotos)

Modelo em `templates/patterns/saga/` (DDL, `SagaDefinition`, `SagaOrchestrator`, `PedidoSagaExemplo`). Requer Postgres, `@EnableScheduling`, Java 17+. Antes de usar, faça a decisão por passo de `faults/consistency.md`: muitos fluxos não precisam de saga.
```java
@Transactional                                          // endpoint (responde 202) ou listener
public void receber(PedidoRecebido e) {
    if (inbox.registrar(..., e.eventId(), ...) == 0) return;   // só no listener
    pedidos.inserir(e.pedidoId(), "PROCESSANDO");
    sagas.iniciar("pedido", e.pedidoId(), json(e));     // mesmo commit; nenhuma chamada remota aqui
}

new SagaDefinition("pedido", Duration.ofMinutes(10), List.of(
    passo("estoque",   COMPENSAVEL,     ctx -> reservar(ctx.chave()), ctx -> cancelarReserva(ctx.chave())),
    passo("pagamento", PONTO_SEM_VOLTA, ctx -> cobrar(ctx.chave()),   ctx -> estornar(ctx.chave())),
    passo("entrega",   REPETIVEL,       ctx -> agendar(ctx.chave()),  ctx -> { })));
```
- `ctx.chave()` = `sagaId:passo`, estável entre tentativas. O destino precisa honrá-la; se não aceita Idempotency-Key, consulte pelo id de negócio antes de repetir.
- `RecusaDefinitiva` (4xx de negócio) compensa; qualquer outra exceção repete com backoff.
- `MAX_TENTATIVAS` × backoff precisa cobrir a queda que você quer suportar (20 ≈ 45 min); até o ponto sem volta, vale também o `prazo` da saga. O que acabar primeiro decide.
- Timeout HTTP de um passo < `LEASE`. Desligue o `@Retry` do cliente usado pela saga: quem repete é ela (uma camada só).
- O contrato do endpoint muda de 201 síncrono para 202 + consulta de status: **combine com quem consome a API antes**.
- Alerta em `INTERVENCAO` > 0 e em saga além do prazo; `retomar(id)` depois de resolver a causa.
- Teste cada passo falhando, a resposta perdida, o crash antes de gravar `CONCLUIDO`, a compensação falhando e dois workers ao mesmo tempo. Asserte o número de efeitos por chave no destino, não só o status da saga.

## 6. Idempotency key (API)

Modelo em `templates/patterns/idempotency/`. Fluxo:
1. `Idempotency-Key` obrigatório no POST de efeito (400 se ausente, se for política).
2. `insert into idempotency_key(key, request_hash, status) values (?, ?, 'IN_PROGRESS')` — **a unique constraint é a trava**, não um `exists` antes.
3. Conflito na chave: mesmo hash + `DONE` → devolve a resposta guardada; mesmo hash + `IN_PROGRESS` → 409 (tente depois); hash diferente → 422.
4. Executa o efeito, grava `status = DONE`, `response_status`, `response_body` — idealmente na mesma transação do efeito.
5. TTL (ex.: 24 h) com limpeza periódica.
Complemente com unique constraint de negócio (ex.: `unique(pedido_id)` em `cobranca`).

## 7. Concorrência no banco

```java
@Entity class Estoque { @Id Long id; int quantidade; @Version long version; }

@Retryable(retryFor = ObjectOptimisticLockingFailureException.class, maxAttempts = 3, backoff = @Backoff(delay = 20, random = true))
@Transactional
public void reservar(long id, int qtd) {
    var e = repo.findById(id).orElseThrow();
    if (e.getQuantidade() < qtd) throw new EstoqueInsuficiente();
    e.setQuantidade(e.getQuantidade() - qtd);           // @Version detecta a corrida no flush
}

// ou atômico, sem ler antes:
@Modifying
@Query("update Estoque e set e.quantidade = e.quantidade - :qtd where e.id = :id and e.quantidade >= :qtd")
int reservarAtomico(long id, int qtd);                   // 0 linhas = insuficiente
```
Deadlock/serialization failure (`CannotAcquireLockException`, SQLState `40001`/`40P01`): retry da **transação inteira** (anotação fora do `@Transactional`), com backoff curto.

## 8. Ciclo de vida

```yaml
server.shutdown: graceful
spring.lifecycle.timeout-per-shutdown-phase: 20s
management:
  endpoint.health.probes.enabled: true                 # automático em Kubernetes
  endpoint.health.group:
    liveness.include: livenessState                    # nunca db/redis/kafka
    readiness.include: readinessState,db               # dependência essencial pode tirar do balanceador
```
Kubernetes: `terminationGracePeriodSeconds` > `timeout-per-shutdown-phase` + `preStop` (`sleep 5–10` para o endpoint sair do Service antes de parar de aceitar conexões); `startupProbe` para apps que demoram a subir; `PodDisruptionBudget`.
Consumers Kafka param no shutdown do contexto e comitam o que concluíram; efeito em andamento + kill = reentrega → idempotência.

## 9. Profile `chaos`

`templates/application-chaos.yaml`: URLs das dependências apontando para o Toxiproxy e Chaos Monkey habilitável via Actuator. Rode a app com `--spring.profiles.active=chaos` (ou `SPRING_PROFILES_ACTIVE=chaos` no compose). Nunca ative em produção; mantenha a dependência do Chaos Monkey num profile Maven/Gradle se o time preferir não empacotá-la.

## 10. Testes que reproduzem a falha

- **Falha de rede/dependência:** `templates/FaultInjectionIT.java` (Toxiproxy + WireMock + Postgres via Testcontainers).
- **Concorrência/duplicidade:** N threads disparando a mesma operação ao mesmo tempo, liberadas por um `CountDownLatch`, e asserção na **invariante** (count no banco), não no status:
```java
var start = new CountDownLatch(1);
var pool = Executors.newFixedThreadPool(20);
var futures = IntStream.range(0, 20).mapToObj(i -> pool.submit(() -> {
    start.await();
    return rest.postForEntity("/pagamentos", req(headers("Idempotency-Key", "k-1")), String.class).getStatusCode();
})).toList();
start.countDown();
for (var f : futures) f.get(10, SECONDS);
assertThat(jdbc.queryForObject("select count(*) from cobranca where pedido_id = 'p-1'", Integer.class)).isEqualTo(1);
```
- **Kafka duplicado:** publique o mesmo evento duas vezes (mesmo `eventId`) e aguarde (`Awaitility`) que o efeito tenha sido aplicado uma vez.
