# Padrões de resiliência — quando usar, quando NÃO usar, anti-padrão

Escolha o padrão pelo **sintoma observado no experimento**, não pela lista. Padrão aplicado sem necessidade adiciona latência, estado e modo de falha novo.

## Mapa sintoma → padrão

| Sintoma | Padrão principal | Complementos |
|---|---|---|
| Threads presas esperando dependência lenta | Timeout | Bulkhead, Circuit breaker |
| Falha transitória (blip, 503 ocasional, deadlock) | Retry com backoff + jitter | Idempotência obrigatória |
| Dependência degradada por minutos derrubando quem chama | Circuit breaker | Fallback, Bulkhead |
| Uma dependência lenta esgota pool de todo o serviço | Bulkhead | Timeout |
| Cliente/dependência sobrecarregados | Rate limiter / Load shedding | Backpressure, Retry budget |
| Efeito duplicado após retry/duplo clique | Idempotency key | Unique constraint |
| Mensagem processada duas vezes | Idempotent consumer (inbox) | Upsert, versão do agregado |
| Banco e evento divergem | Transactional outbox | Idempotent consumer do lado de lá |
| Fluxo entre serviços para no meio | Saga com compensação | Estados explícitos, timeout de saga |
| Reentrega repete chamadas remotas apesar da inbox | Saga iniciada na transação da inbox | Idempotency key por passo |
| Lote refeito repete os primeiros itens | Progresso + chave por item | DLT por item |
| Atualização concorrente perdida / oversell | Optimistic lock / update condicional | Retry do conflito |
| Requisição perdida em deploy | Graceful shutdown + readiness | Idempotência para o retry do cliente |
| Poison message trava a partição | DLT + retry topic | Alerta de DLT não vazia |

## Catálogo

### Timeout
- **Use:** em toda chamada de I/O, sem exceção. Connect curto (≈ 0,5–2 s), read pelo p99 saudável da dependência × 2–3.
- **Não use:** timeout maior que o de quem chama (o trabalho continua depois que ninguém espera).
- **Anti-padrão:** um timeout global gigante "para não dar erro"; timeout só de connect e não de read; `TimeLimiter` do Resilience4j em chamada bloqueante achando que cancela a thread (ele só para de esperar — o I/O continua; o timeout real é no cliente HTTP/driver).

### Retry com backoff exponencial + jitter
- **Use:** falhas transitórias (connect refused, 502/503/504, reset, deadlock/serialization failure) em operação **idempotente**.
- **Não use:** em 4xx (exceto 408/429), em erro de negócio, em operação com efeito sem idempotency key, quando a dependência está fora por minutos (aí é circuit breaker).
- **Anti-padrão:** retry em todas as camadas (multiplicação exponencial); sem jitter (todos os clientes voltam juntos = retry storm); retry dentro de transação aberta segurando lock; `retryExceptions` vazio (tenta em tudo, inclusive NPE).

### Circuit breaker
- **Use:** dependência que degrada por períodos; quer falhar rápido e dar fôlego para ela voltar. Configure por taxa de falha **e** de chamadas lentas (`slowCallRateThreshold`).
- **Não use:** em chamada cujo erro é de negócio (`ignoreExceptions` para 4xx/validação); com volume tão baixo que `minimumNumberOfCalls` nunca é atingido (não abre nunca).
- **Anti-padrão:** CB sem métrica/alerta (aberto e ninguém sabe); um CB para várias dependências diferentes (uma lenta abre para todas); fallback que esconde que o CB está aberto em fluxo crítico.

### Bulkhead
- **Use:** isolar dependências para que uma lenta não consuma todas as threads/conexões. Semáforo (padrão) para chamadas síncronas; thread pool para isolar de verdade.
- **Não use:** com limite maior que o pool real (Tomcat 200, Hikari 10 → bulkhead 50 no banco não protege nada).
- **Anti-padrão:** bulkhead sem timeout (as vagas ficam presas do mesmo jeito); `maxWaitDuration` longo.

### Rate limiter / Load shedding / Backpressure
- **Use:** proteger dependência com cota (rate limiter no cliente), proteger o próprio serviço rejeitando cedo com 503/429 quando saturado (load shedding), reduzir consumo quando o downstream não acompanha (backpressure: pausar consumer, limitar `max.poll.records`, filas limitadas).
- **Não use:** fila ilimitada "para não perder nada" (vira memória infinita e latência infinita).
- **Anti-padrão:** rejeitar depois de já ter feito o trabalho caro; 503 sem `Retry-After`.

### Fallback / degradação
- **Use:** quando existe resposta degradada **aceitável para o negócio**: frete estimado, recomendações genéricas, dado em cache marcado como stale, pedido aceito como `PENDENTE` para processar depois.
- **Não use:** para pagamento, saldo, estoque ou autorização — fingir sucesso cria inconsistência pior que o erro.
- **Anti-padrão:** fallback que retorna `null`/lista vazia silenciosamente; fallback que chama outra dependência igualmente frágil; fallback capturando `Throwable` (esconde bugs).

### Idempotency key (API)
- **Use:** todo POST/PATCH com efeito que o cliente pode repetir (pagamento, pedido, transferência). O cliente gera a chave; o servidor guarda chave + hash do payload + status + resposta.
- **Não use:** como substituto de unique constraint de negócio — são complementares.
- **Anti-padrão:** `if (!repo.existsByKey(k)) save(...)` sem unique constraint (race); guardar a chave mas não a resposta (o retry não recebe o mesmo resultado); aceitar a mesma chave com payload diferente; chave sem TTL.

### Idempotent consumer (inbox)
- **Use:** todo consumer com efeito. Tabela `processed_messages(event_id unique)` gravada **na mesma transação** do efeito; ou efeito naturalmente idempotente (upsert por chave, `set status = X where status = Y`).
- **Não use:** dedupe só em memória/cache (reinício ou rebalance perde).
- **Anti-padrão:** comitar o offset antes do efeito (perde mensagem); efeito antes e marca de processado em outra transação (duplica); `saldo = saldo + valor` sem dedupe.

### Transactional outbox
- **Use:** quando a mudança de estado e a publicação do evento precisam acontecer juntas. Grava o evento numa tabela `outbox` na mesma transação; um relay (poller ou CDC/Debezium) publica e marca.
- **Não use:** para evento puramente interno do processo (use `@TransactionalEventListener(AFTER_COMMIT)` se perder em crash for aceitável).
- **Anti-padrão:** relay sem idempotência do lado consumidor (o relay publica pelo menos uma vez); outbox sem limpeza; `kafkaTemplate.send` dentro de `@Transactional` achando que é atômico com o banco.

### Saga
- **Use:** fluxo de negócio que atravessa serviços sem transação distribuída. Orquestrada (um coordenador com estado) quando o fluxo é complexo; coreografada (eventos) quando é curto.
- **Não use:** quando dá para manter o fluxo num serviço/transação só; para um único efeito remoto (outbox ou `PENDENTE` + chave basta); para passo acessório como e-mail (outbox). Dezenas de passos, espera humana ou de dias: motor de workflow (Temporal, Camunda).
- **Como:** compensáveis → ponto sem volta → repetíveis. Decisão por passo em `faults/consistency.md`; código em `templates/patterns/saga/`.
- **Anti-padrão:** `try/catch` com `compensar()` em memória; tratar timeout como "não aconteceu"; compensação não idempotente; sem timeout (saga parada para sempre em `AGUARDANDO_PAGAMENTO`); estados implícitos (booleans espalhados).

### Optimistic lock / update condicional
- **Use:** read-modify-write concorrente: `@Version` na entidade + retry do `OptimisticLockingFailureException`, ou update condicional atômico (`update estoque set qtd = qtd - :n where id = :id and qtd >= :n`, checando linhas afetadas).
- **Não use:** lock pessimista por padrão (segura conexão e cria deadlock); `synchronized` (não vale com 2 instâncias).
- **Anti-padrão:** `findById` → `setQtd(getQtd() - n)` → `save` sem versão; `@Version` sem tratar o conflito (vira 500).

### Graceful shutdown + probes
- **Use:** `server.shutdown=graceful` + `spring.lifecycle.timeout-per-shutdown-phase`; readiness fica `OUT_OF_SERVICE` ao receber SIGTERM; `preStop` curto para o balanceador tirar o pod; liveness só com o estado interno da app.
- **Anti-padrão:** liveness checando banco/Redis/Kafka (dependência cai → todos os pods reiniciam em loop); `terminationGracePeriodSeconds` menor que o tempo de drenagem.

### DLT + retry topic
- **Use:** mensagem que falha repetidamente não pode bloquear a partição: `DefaultErrorHandler` com `DeadLetterPublishingRecoverer` ou `@RetryableTopic`; exceções não recuperáveis (desserialização, validação) direto para DLT.
- **Anti-padrão:** retry infinito na mesma mensagem (partição parada, lag crescendo); DLT sem alerta e sem processo de reprocessamento.

### Cache stale / tolerant reader / contract test
- **Stale-while-error:** servir o último valor bom quando a origem falha, marcado como stale e com idade máxima.
- **Tolerant reader:** ignore campos desconhecidos (`FAIL_ON_UNKNOWN_PROPERTIES=false`, padrão no Spring Boot), trate enum desconhecido; **contract test** (Spring Cloud Contract/Pact) pega quebra antes do deploy.

## Composição (ordem importa)

Ordem dos aspects do Resilience4j no Spring Boot (de fora para dentro): **Retry ( CircuitBreaker ( RateLimiter ( TimeLimiter ( Bulkhead ( chamada ) ) ) ) )**. Consequências:
- Cada tentativa do retry passa pelo CB: com o CB aberto, o retry recebe `CallNotPermittedException` — inclua-a em `ignoreExceptions` do retry para não tentar de novo contra o circuito aberto.
- O fallback do método é aplicado na camada mais externa que o declara.
- Orçamento de tempo: `maxAttempts × timeout + soma dos backoffs < timeout de quem chama`.
