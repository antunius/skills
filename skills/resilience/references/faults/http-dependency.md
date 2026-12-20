# Falhas de dependência HTTP

API externa ou outro microserviço chamado por HTTP. É a falha mais comum e a que mais derruba em cascata: uma dependência lenta prende threads do Tomcat (padrão 200) até o serviço inteiro parar de responder, inclusive nas rotas que nem usam a dependência. Todos os cenários assumem o profile `chaos` apontando a URL da dependência para o Toxiproxy (rede) ou WireMock (semântica HTTP), ver `injectors.md` §1–2.

## Latência alta

**Sintoma:** p99 de todas as rotas sobe junto, não só da que chama a dependência; `tomcat_threads_busy_threads` encosta em `server.tomcat.threads.max`; health do Actuator demora ou dá timeout; CPU baixa (threads esperando I/O).

**Como injetar:** Toxiproxy `latency` na resposta.
```yaml
faults:
  - type: toxic
    proxy: frete
    toxic: latency
    attributes: {latency: 3000, jitter: 500}
load: {method: POST, path: /checkout, body: {pedidoId: p-1}, requests: 300, concurrency: 50, client_timeout_s: 10}
```

**O que quebra sem proteção:** sem read timeout, cada requisição segura uma thread por 3 s; com 50 concorrentes e 200 threads o pool satura em segundos e o resto enfileira em `accept-count`. Rotas sem relação com o frete ficam lentas também.

**Padrão correto:** read timeout pelo p99 saudável × 2–3 no cliente (`java-spring.md` §2) + bulkhead por dependência menor que o pool de threads (§3) + circuit breaker com `slow-call-duration-threshold` abaixo do timeout, para abrir por lentidão antes de abrir por erro. Fallback só se houver degradação aceitável (frete estimado, ver `patterns.md` Fallback).
```yaml
resilience4j.circuitbreaker.instances.frete:
  sliding-window-size: 50
  minimum-number-of-calls: 20
  failure-rate-threshold: 50
  slow-call-duration-threshold: 600ms   # < read timeout de 800 ms
  slow-call-rate-threshold: 50
  wait-duration-in-open-state: 10s
resilience4j.bulkhead.instances.frete: {max-concurrent-calls: 20, max-wait-duration: 0}
```

**Erro comum ao aplicar:** usar `@TimeLimiter` em método bloqueante achando que limita o tempo (só vale para `CompletableFuture`; o I/O continua); timeout só de connect; `slow-call-duration-threshold` maior que o read timeout (a chamada vira erro antes de contar como lenta, e o CB por lentidão nunca dispara).

**Como verificar:** `assertions.max_p99_ms` ≤ timeout × tentativas + folga; rota de controle (ex.: `GET /produtos`) com p99 igual ao baseline durante a falha; métrica `resilience4j_circuitbreaker_state{name="frete"}` vai para `open`.

## Timeout / blackhole

**Sintoma:** como latência, mas pior: requisições nunca terminam, conexões ficam `ESTABLISHED` sem tráfego; com cliente sem timeout, threads presas indefinidamente (thread dump cheio de `SocketInputStream.read`).

**Como injetar:** toxic `timeout` com `timeout: 0` (aceita a conexão e nunca responde). Para conexão recusada, `proxy-down`.
```yaml
faults:
  - type: toxic
    proxy: frete
    toxic: timeout
    attributes: {timeout: 0}
```

**O que quebra sem proteção:** `SimpleClientHttpRequestFactory` e `RestTemplate` padrão não têm read timeout: o serviço trava até reiniciar. Feign sem config usa 60 s de read.

**Padrão correto:** connect timeout 0,5–2 s e read timeout explícitos em **todo** cliente (`java-spring.md` §2); CB abre por `ResourceAccessException` (timeout de socket) gravada como falha.

**Erro comum ao aplicar:** configurar o timeout num bean e o código usar outro (`new RestTemplate()` solto, `WebClient.create()`); timeout no `RestTemplateBuilder` mas o cliente é Feign; confiar no timeout do gateway/ingress (ele corta a resposta, mas a thread do serviço continua presa).

**Como verificar:** nenhuma requisição acima de `read timeout × maxAttempts + backoff`; `assertions.max_p99_ms` com esse orçamento; depois do `finally`, o p99 volta ao baseline em ≤ `wait-duration-in-open-state` + 1 janela.

## 5xx intermitente

**Sintoma:** taxa de erro proporcional à da dependência (ou maior, se a falha é amplificada); picos de `HttpServerErrorException` no log.

**Como injetar:** WireMock com cenário alternando 503 e 200 (dois stubs), ou toxic `reset_peer` com `toxicity` < 1 para falha de conexão intermitente.
```yaml
faults:
  - type: wiremock
    url: http://localhost:8089
    mapping:
      scenarioName: flaky
      requiredScenarioState: Started
      newScenarioState: falhou
      request: {method: POST, urlPath: /cotacoes}
      response: {status: 503}
  - type: wiremock
    url: http://localhost:8089
    mapping:
      scenarioName: flaky
      requiredScenarioState: falhou
      newScenarioState: Started
      request: {method: POST, urlPath: /cotacoes}
      response: {status: 200, jsonBody: {valor: 19.9}}
```

**O que quebra sem proteção:** sem retry, 50% de erro para o usuário numa falha que um segundo pedido resolveria.

**Padrão correto:** retry com backoff exponencial + jitter, 2–3 tentativas, só em `HttpServerErrorException`/`ResourceAccessException`, e **só** se a operação for idempotente (GET, PUT idempotente, POST com idempotency key, ver `business-rules.md`). Resilience4j 2.x: `enable-exponential-backoff: true` + `enable-randomized-wait: true` juntos dão backoff exponencial aleatório.
```yaml
resilience4j.retry.instances.frete:
  max-attempts: 3                      # inclui a primeira chamada
  wait-duration: 200ms
  enable-exponential-backoff: true
  exponential-backoff-multiplier: 2
  enable-randomized-wait: true
  retry-exceptions: [org.springframework.web.client.HttpServerErrorException, org.springframework.web.client.ResourceAccessException]
  ignore-exceptions: [org.springframework.web.client.HttpClientErrorException, io.github.resilience4j.circuitbreaker.CallNotPermittedException]
```

**Erro comum ao aplicar:** retry em POST de efeito sem idempotency key (cobrança duplicada); retry também no gateway e no cliente (multiplicação, ver `overload.md`); `retry-exceptions` vazio (tenta em NPE e em 400).

**Como verificar:** `max_error_rate` ≈ 0 com 50% de falha alternada; contagem de requisições no WireMock (`POST /__admin/requests/count`) ≤ requisições × `max-attempts`; invariante de negócio se a operação tem efeito.

## 429 Too Many Requests

**Sintoma:** erro em rajadas quando o volume passa da cota do fornecedor; piora se os retries batem imediatamente.

**Como injetar:** stub WireMock com `Retry-After`.
```yaml
faults:
  - type: wiremock
    url: http://localhost:8089
    mapping: {request: {method: GET, urlPathPattern: /precos/.*}, response: {status: 429, headers: {Retry-After: "2"}}}
```

**O que quebra sem proteção:** retry sem espera amplia o 429 e pode levar a bloqueio da conta; CB conta 429 como falha e abre para todos.

**Padrão correto:** rate limiter **no cliente** abaixo da cota (`@RateLimiter`, `limit-for-period`/`limit-refresh-period`); retry em 429 respeitando `Retry-After` (Resilience4j não lê o header sozinho: use um `RetryConfigCustomizer` com `intervalBiFunction` que extrai o valor da exceção); 429 fora do `record-exceptions` do CB, ou contado separadamente.

**Erro comum ao aplicar:** rate limiter por instância calculado com a cota global (3 réplicas × cota = 3× a cota); `timeout-duration` do rate limiter longo, transformando cota em fila de threads.

**Como verificar:** requisições recebidas pelo WireMock por segundo ≤ cota; nenhum retry antes de `Retry-After`; CB permanece `closed`.

## Resposta malformada / truncada

**Sintoma:** `HttpMessageNotReadableException`/`RestClientException` com `JsonEOFException` ou "Premature EOF"; 500 para o usuário com stack trace de Jackson.

**Como injetar:** `limit_data` corta a resposta no meio; WireMock `fault: MALFORMED_RESPONSE_CHUNK` ou corpo inválido.
```yaml
faults:
  - type: toxic
    proxy: frete
    toxic: limit_data
    attributes: {bytes: 120}
```

**O que quebra sem proteção:** a exceção vaza como 500; retry em erro de parse repete algo que vai falhar de novo; um fallback genérico em `Exception` esconde que o fornecedor está mandando lixo.

**Padrão correto:** resposta truncada por rede (I/O) é transitória → retry; corpo bem entregue mas inválido é permanente → sem retry, conta como falha do CB, vira erro tratado (502 para o cliente) com log do corpo (sanitizado). Valide o DTO na fronteira (`@Valid`/checagem explícita de campos obrigatórios).

**Erro comum ao aplicar:** `retry-exceptions: [RestClientException]` (é superclasse de quase tudo, inclusive parse); fallback em `Throwable`.

**Como verificar:** status 502/degradado em vez de 500; `assertions.expect_status` com os códigos aceitos; nenhuma tentativa extra no WireMock para corpo inválido.

## Contrato mudou

**Sintoma:** depois de deploy do fornecedor: campo `null` onde nunca foi, `InvalidFormatException` em enum, valores zerados silenciosamente (campo renomeado).

**Como injetar:** stub WireMock com campo renomeado, campo extra e enum novo (`mapping_file` com a versão nova da resposta).
```yaml
faults:
  - type: wiremock
    url: http://localhost:8089
    mapping:
      request: {method: POST, urlPath: /cotacoes}
      response: {status: 200, jsonBody: {valorTotal: 19.9, modalidade: DRONE, prazoDias: 2, novoCampo: x}}
```

**O que quebra sem proteção:** enum desconhecido quebra a desserialização (500); campo renomeado vira `null`/0 e o pedido sai com frete grátis — o pior caso, porque não dá erro.

**Padrão correto:** tolerant reader: campo desconhecido ignorado (padrão do Boot), `spring.jackson.deserialization.read-unknown-enum-values-using-default-value: true` + `@JsonEnumDefaultValue DESCONHECIDO`; campos obrigatórios validados explicitamente (falhar alto quando falta, não seguir com zero); contract test (Spring Cloud Contract, Pact) no CI dos dois lados.

**Erro comum ao aplicar:** `FAIL_ON_UNKNOWN_PROPERTIES=true` "por segurança"; tolerar ausência de campo obrigatório com default 0; contract test só do lado do consumidor, sem o provedor verificar.

**Como verificar:** invariante de negócio sobre o valor (`select count(*) from pedido where frete is null or frete = 0` = 0); campo obrigatório ausente gera erro explícito, não pedido gravado.

## Resumo

| Falha | Injetor | Padrão | Erro comum |
|---|---|---|---|
| Latência | toxic `latency` | timeout + bulkhead + CB por chamada lenta | `@TimeLimiter` em código bloqueante |
| Blackhole | toxic `timeout` 0 | connect + read timeout em todo cliente | cliente sem o bean configurado |
| 5xx intermitente | WireMock cenário / `reset_peer` parcial | retry + backoff + jitter (idempotente) | retry em POST sem idempotency key |
| 429 | WireMock 429 + `Retry-After` | rate limiter no cliente + retry respeitando `Retry-After` | cota global aplicada por instância |
| Malformada/truncada | toxic `limit_data`, WireMock fault | retry só no I/O; parse = 502 tratado | retry em `RestClientException` |
| Contrato mudou | WireMock resposta nova | tolerant reader + validação + contract test | default silencioso em campo obrigatório |
