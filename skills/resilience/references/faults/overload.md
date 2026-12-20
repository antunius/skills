# Sobrecarga e falha em cascata

Sobrecarga é quando o serviço recebe mais trabalho do que consegue terminar. O perigo não é ficar lento: é que, sem limite, ele aceita tudo, enfileira, cada requisição demora mais, os clientes desistem e refazem, e o serviço passa a gastar 100% da capacidade em trabalho que ninguém mais espera (goodput zero com CPU no máximo). A defesa é recusar cedo e barato, limitar filas e fazer o tempo de quem chama valer em toda a cadeia. Para medir capacidade sem falha, use k6/Gatling; aqui o foco é o comportamento **além** da capacidade.

## Pico de tráfego

**Sintoma:** p99 cresce sem limite; `tomcat_threads_busy_threads` no máximo; conexões esperando em `accept-count`; timeouts do cliente em todas as rotas; depois de o pico passar, o serviço demora para voltar (fila acumulada).

**Como injetar:** carga acima da capacidade medida, com um recurso limitado para baratear o teste.
```yaml
faults:
  - type: docker
    action: limit
    container: app
    cpus: "0.5"
    restore_cpus: "2"
load: {method: POST, path: /checkout, body: {pedidoId: p-1}, requests: 3000, concurrency: 300, client_timeout_s: 2, idempotency_key: unique}
assertions:
  expect_status: [200, 201, 503]
  max_p99_ms: 2000
```

**O que quebra sem proteção:** Tomcat aceita até `max-connections` (8192) e enfileira em `accept-count` (100); todas as requisições ficam lentas em vez de algumas falharem rápido; com threads virtuais (`spring.threads.virtual.enabled: true`) não há nem o limite de 200 threads: o gargalo muda para o pool do Hikari ou para a dependência, sem proteção nenhuma.

**Padrão correto:** load shedding: limite de concorrência na entrada e rejeição imediata com 503 + `Retry-After` quando cheio, preservando latência para quem entrou. Em Spring MVC, um `@Bulkhead` semáforo com `max-wait-duration: 0` (ou um filtro com `Semaphore.tryAcquire()`) nas rotas caras; rotas de health e baratas fora do limite. Priorize: rejeite primeiro o tráfego menos importante (relatórios, background) antes do checkout.

**Erro comum ao aplicar:** rejeitar depois de já ter feito o trabalho caro (autenticação pesada, consulta ao banco); 503 sem `Retry-After` (o cliente refaz imediatamente); limite maior que o que o banco aguenta; aplicar o limite e manter um gateway com retry automático em 503 (a rejeição vira multiplicação, ver "Retry storm").

**Como verificar:** sob o pico, as requisições aceitas mantêm p99 ≤ meta e as excedentes recebem 503 em poucos ms; ao fim da carga o p99 volta ao baseline imediatamente (sem fila acumulada).

## Retry storm

**Sintoma:** uma falha curta da dependência vira minutos de indisponibilidade; o tráfego recebido pela dependência é múltiplo do tráfego dos usuários; picos sincronizados a cada N ms (retries sem jitter).

**Como injetar:** dependência com erro intermitente e clientes com retry em várias camadas; meça a amplificação no WireMock.
```yaml
faults:
  - type: wiremock
    url: http://localhost:8089
    mapping:
      request: {method: POST, urlPath: /cotacoes}
      response: {status: 503}
load: {method: POST, path: /checkout, body: {pedidoId: p-1}, requests: 100, concurrency: 20, retries: 2}
invariants:
  - name: amplificação máxima de 3x na dependência
    command: "curl -s -XPOST localhost:8089/__admin/requests/count -d '{\"method\":\"POST\",\"urlPath\":\"/cotacoes\"}' | sed 's/[^0-9]//g'"
    expect_max: 300
```

**O que quebra sem proteção:** cliente (3 tentativas) × serviço com `@Retry` (3) × Feign `Retryer` (5) = 45 chamadas por ação do usuário; sem jitter, todos voltam no mesmo instante e a dependência que estava se recuperando cai de novo.

**Padrão correto:** retry em **uma camada só**, a mais próxima da falha que conhece a idempotência (`patterns.md` Retry); backoff exponencial com jitter; orçamento de retry: circuit breaker abrindo pela taxa de falha corta os retries quando a falha deixa de ser transitória (inclua `CallNotPermittedException` no `ignore-exceptions` do retry, `java-spring.md` §3); servidor devolve `Retry-After` e o cliente respeita. Feign: desligue o `Retryer` (`Retryer.NEVER_RETRY`, o padrão do Spring Cloud OpenFeign) se o Resilience4j já tenta.

**Erro comum ao aplicar:** jitter "fixo" (mesmo atraso aleatório sorteado uma vez na subida); retry também no service mesh/ingress sem ninguém saber; inverter a ordem dos aspects (CB por fora do retry, mexendo em `retryAspectOrder`/`circuitBreakerAspectOrder`): o CB passa a contar só o resultado final e demora 3× mais para abrir.

**Como verificar:** invariante de amplificação ≤ `max-attempts` × requisições (aqui, `retries` do cliente já simula a camada externa: o serviço não deveria somar outra); depois do `finally`, a dependência volta sem novo pico.

## Fila de threads crescendo

**Sintoma:** memória sobe devagar durante o incidente; `executor_queued_tasks` (Micrometer) crescendo; trabalho executado minutos depois de pedido; OOM no fim.

**Como injetar:** carga em rota que delega para `@Async`/`ThreadPoolTaskExecutor` com o processamento lento.
```yaml
faults:
  - type: chaos-monkey
    actuator: http://localhost:8080/actuator/chaosmonkey
    assaults: {level: 1, latencyActive: true, latencyRangeStart: 2000, latencyRangeEnd: 3000}
    watchers: {service: true}
load: {method: POST, path: /notificacoes, body: {usuarioId: u-1}, requests: 2000, concurrency: 50}
```

**O que quebra sem proteção:** `spring.task.execution.pool.queue-capacity` padrão é ilimitado (`Integer.MAX_VALUE`) e com fila ilimitada o pool nunca passa de `core-size`; `Executors.newFixedThreadPool` também usa fila ilimitada. Tudo é aceito, nada termina a tempo.

**Padrão correto:** filas limitadas com política de rejeição explícita (`queue-capacity` finito; `RejectedExecutionException` → 503, ou `CallerRunsPolicy` para backpressure natural em quem submete); trabalho que precisa sobreviver vai para Kafka/tabela, não fila em memória; consumidores com backpressure (`messaging.md` "Consumer lag").

**Erro comum ao aplicar:** `CallerRunsPolicy` num executor usado pela thread do Tomcat sem perceber que a requisição HTTP passa a executar o trabalho inteiro; fila limitada sem métrica (rejeição silenciosa).

**Como verificar:** `executor_queued_tasks` ≤ capacidade durante a falha; requisições excedentes recebem 503 rápido; heap estável.

## Dependência lenta virando cascata

**Sintoma:** serviço C fica lento; B, que chama C, fica lento; A, que chama B, cai. O alerta dispara em A, que não tem culpa. Traces mostram tempo esperando em cada salto.

**Como injetar:** latência na dependência mais funda, com a cadeia inteira no compose; assertions na ponta.
```yaml
faults:
  - type: toxic
    proxy: servico-c
    toxic: latency
    attributes: {latency: 5000}
load: {method: GET, path: /a/resumo, requests: 300, concurrency: 30, client_timeout_s: 3}
assertions: {max_p99_ms: 1500, max_error_rate: 0.05}
```

**O que quebra sem proteção:** timeouts maiores conforme se desce na cadeia (A espera 3 s, B espera 5 s por C): B continua trabalhando para requisições que A já abandonou; cada nível segura threads e conexões.

**Padrão correto:** timeouts propagados (deadline): a borda define o orçamento e repassa o tempo restante (header como `X-Request-Deadline` com instante absoluto, ou `grpc-timeout`); cada salto usa `min(timeout local, deadline - agora - margem)` e não inicia trabalho se o deadline já passou. Timeouts decrescentes ao descer na cadeia; bulkhead + CB por dependência em cada salto (`http-dependency.md`); fallback na camada que tem degradação aceitável.

**Erro comum ao aplicar:** deadline relativo (`timeout: 2s`) repassado sem descontar o tempo já gasto; propagar deadline e ignorá-lo no banco (a query segue até o `statement_timeout`); timeouts iguais em todos os níveis (o de cima expira junto com o de baixo e nenhum consegue dar fallback).

**Como verificar:** p99 de A ≤ orçamento com C lento; B para de chamar C após o deadline (contagem no proxy/WireMock cai); A responde degradado em vez de erro.

## Resumo

| Falha | Injetor | Padrão | Erro comum |
|---|---|---|---|
| Pico de tráfego | carga acima da capacidade + `docker limit cpus` | load shedding (503 + `Retry-After`), bulkhead semáforo na entrada | rejeitar depois do trabalho caro |
| Retry storm | WireMock 503 + retries em camadas | retry numa camada, jitter, CB como orçamento, `Retry-After` | retry também no gateway/mesh |
| Fila crescendo | Chaos Monkey latência em `@Async` | filas limitadas + rejeição explícita | `queue-capacity` padrão ilimitado |
| Cascata | toxic `latency` na dependência funda | deadline propagado, timeouts decrescentes, bulkhead + CB por salto | deadline relativo sem descontar |
