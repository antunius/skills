# Falhas de mensageria (Kafka + Spring Kafka 3)

Kafka entrega **pelo menos uma vez** por padrão: duplicata é comportamento normal (crash antes do commit, rebalance, retry do producer antigo, relay do outbox), não exceção. A ordem só existe dentro de uma partição. O lado de negócio dessas falhas (saldo, estoque, efeito aplicado duas vezes) está aprofundado em `business-rules.md`; aqui fica a mecânica do broker, producer e consumer. Kafka atrás do Toxiproxy exige ajustar `advertised.listeners` (`injectors.md` §1); para queda do broker, `docker stop/pause` é mais simples.

## Broker fora

**Sintoma (producer):** `kafkaTemplate.send()` bloqueia até `max.block.ms` (padrão 60 s) esperando metadados, threads HTTP presas; depois `TimeoutException`. **(consumer):** log de `Connection to node -1 could not be established`, lag congelado, nenhum erro para o usuário.

**Como injetar:**
```yaml
faults:
  - type: docker
    action: pause          # pause = conexões penduradas (pior caso); stop = conexão recusada
    container: kafka
load: {method: POST, path: /pedidos, body: {clienteId: c-1, itens: [{sku: A, qtd: 1}]}, requests: 100, concurrency: 10, idempotency_key: unique}
```

**O que quebra sem proteção:** a API de pedidos para porque publica síncrono no caminho da requisição; com `send().get()` sem timeout, para por 60 s por requisição. Se o pedido já foi gravado, o evento se perde (dual write, ver `consistency.md`).

**Padrão correto:** a requisição não depende do broker: grava no banco + outbox (`java-spring.md` §5) e o relay publica quando o broker voltar. Se publicar direto for aceitável, `max.block.ms` 1–2 s, `delivery.timeout.ms` ≥ `linger.ms + request.timeout.ms`, e tratar o `CompletableFuture` do `send()` (Spring Kafka 3 retorna `CompletableFuture<SendResult>`).

**Erro comum ao aplicar:** reduzir `max.block.ms` e ignorar a exceção (evento perdido com 201 para o cliente); `send()` assíncrono sem callback de falha.

**Como verificar:** POST continua < orçamento com broker pausado; após o `finally`, invariante "todo pedido tem evento" (`select count(*) from outbox where published_at is null` chega a 0 após alguns segundos; use `command` com espera).

## Entrega duplicada (at-least-once)

**Sintoma:** efeito aplicado duas vezes: e-mail duplicado, saldo creditado em dobro, estoque baixado duas vezes. Aparece após deploy, rebalance ou crash do consumer.

**Como injetar:** publicar o mesmo evento duas vezes (mesmo `eventId`), ou matar o consumer no meio do processamento (`docker kill` com `when: during`) para a reentrega real.
```yaml
faults:
  - type: kafka-publish
    broker: localhost:9092
    topic: pagamentos
    via: docker:kafka
    messages:
      - {key: conta-1, value: '{"eventId":"e-1","contaId":"conta-1","valor":100}'}
    repeat: 3
```

**O que quebra sem proteção:** listener com `saldo = saldo + valor` aplica 3×. `enable.idempotence=true` no producer não ajuda: ele deduplica retries do producer **no broker**, não reentrega ao consumer.

**Padrão correto:** idempotent consumer com inbox (`processed_messages(event_id unique)` na mesma transação do efeito, `java-spring.md` §4) ou efeito naturalmente idempotente (upsert, update condicional). Detalhes de negócio em `business-rules.md` "Mensagem Kafka reentregue".

**Erro comum ao aplicar:** dedupe em `Set`/Caffeine/Redis com TTL (rebalance ou restart perde); inbox gravada em outra transação ou depois do efeito; `eventId` gerado pelo consumer em vez de vir no evento.

**Como verificar:** invariante `select saldo from conta where id = 'conta-1'` = saldo inicial + 100; `select count(*) from processed_messages where event_id = 'e-1'` = 1.

## Fora de ordem

**Sintoma:** estado final errado sem erro nenhum: pedido `CANCELADO` volta para `PAGO`, endereço antigo sobrescreve o novo.

**Como injetar:** publicar a sequência invertida (mesma chave, então mesma partição: simula o producer que publicou fora de ordem ou o retry que reordenou), ou chaves diferentes para o mesmo agregado.
```yaml
faults:
  - type: kafka-publish
    broker: localhost:9092
    topic: pedido-status
    via: docker:kafka
    messages:
      - {key: p-1, value: '{"eventId":"e-10","pedidoId":"p-1","status":"PAGO","versao":2}'}
      - {key: p-1, value: '{"eventId":"e-11","pedidoId":"p-1","status":"CANCELADO","versao":3}'}
    order: reverse
```

**O que quebra sem proteção:** chave aleatória ou `null` espalha eventos do mesmo pedido por partições, consumidos em paralelo; "último que chega vence".

**Padrão correto:** chave = id do agregado (`send(topic, pedidoId, evento)`); producer com `enable.idempotence=true` (preserva ordem com `max.in.flight.requests.per.connection` ≤ 5); versão/sequence no evento e descarte do obsoleto no consumer. Detalhes em `business-rules.md` "Eventos fora de ordem".

**Erro comum ao aplicar:** ordenar por timestamp do evento (relógios diferem, ver `network-infra.md`); aumentar partições de um tópico existente (a chave muda de partição e a ordem quebra na transição); `concurrency` do container achando que paraleliza dentro da partição (não paraleliza; paraleliza entre partições).

**Como verificar:** invariante `http: GET …/pedidos/p-1`, `json_path: status`, e versão final = 3 via SQL.

## Mensagem envenenada (poison pill)

**Sintoma:** lag de **uma** partição cresce sem parar; o mesmo erro no log em loop; com `ErrorHandlingDeserializer` ausente, `SerializationException` antes do listener e o consumer não avança.

**Como injetar:** publicar um valor inválido no meio de mensagens válidas.
```yaml
faults:
  - type: kafka-publish
    broker: localhost:9092
    topic: pagamentos
    via: docker:kafka
    messages:
      - {key: conta-1, value: '{"eventId":"e-20","contaId":"conta-1","valor":10}'}
      - {key: conta-1, value: 'isso-nao-e-json'}
      - {key: conta-1, value: '{"eventId":"e-21","contaId":"conta-1","valor":10}'}
```

**O que quebra sem proteção:** partição bloqueada; e-21 nunca é processada.

**Padrão correto:** `ErrorHandlingDeserializer` envolvendo o deserializer real; `DefaultErrorHandler` com `DeadLetterPublishingRecoverer`, backoff limitado e exceções não recuperáveis (desserialização, validação) direto para a DLT (`java-spring.md` §4); ou `@RetryableTopic` para retry não bloqueante (sacrifica a ordem durante o retry). Alerta em DLT não vazia (skill `observability`) e processo de reprocessamento.

**Erro comum ao aplicar:** `FixedBackOff` com tentativas infinitas; `@RetryableTopic` num fluxo que depende de ordem; DLT que ninguém lê; capturar a exceção dentro do listener e só logar (mensagem perdida em silêncio).

**Como verificar:** e-21 aplicada (saldo +20); `command` contando mensagens na DLT (`kcat -C -t pagamentos-dlt -e -q | wc -l`) = 1.

## Consumer lag

**Sintoma:** `kafka_consumergroup_lag` (ou `records-lag-max`) crescendo; efeitos atrasados minutos; eventualmente `max.poll.interval.ms` estoura e o consumer sai do grupo (rebalance em loop).

**Como injetar:** deixar o processamento lento (Chaos Monkey no service do listener) ou limitar CPU do consumer, e publicar volume.
```yaml
faults:
  - type: chaos-monkey
    actuator: http://localhost:8081/actuator/chaosmonkey
    assaults: {level: 1, latencyActive: true, latencyRangeStart: 500, latencyRangeEnd: 1500}
    watchers: {service: true}
  - type: docker
    action: limit
    container: app-worker
    cpus: "0.5"
    restore_cpus: "2"
```

**O que quebra sem proteção:** `max.poll.records` 500 × 1,5 s = 750 s > `max.poll.interval.ms` (300 s): o consumer é expulso, a partição vai para outro, que também estoura; o lote é reprocessado (duplicatas) e nada avança.

**Padrão correto:** `max.poll.records` × tempo por registro p99 < `max.poll.interval.ms` com folga; competing consumers (`concurrency` ≤ número de partições, réplicas da app); backpressure: pausar o container (`KafkaListenerEndpointRegistry` → `pause()`) quando o downstream está degradado em vez de falhar tudo para a DLT.

**Erro comum ao aplicar:** aumentar `max.poll.interval.ms` para horas (esconde consumer travado); `concurrency` maior que as partições (threads ociosas); processar em `@Async` dentro do listener (o offset é comitado antes do efeito).

**Como verificar:** lag volta a 0 em tempo T após o `finally`; nenhum `Member … leaving group` no log durante a falha; invariante de efeito único (duplicatas aparecem justamente aqui).

## Rebalance

**Sintoma:** pausas de segundos a minutos em todo o grupo durante deploys/escala; duplicatas nos segundos seguintes; `CommitFailedException`.

**Como injetar:** matar uma das instâncias do consumer durante publicação contínua.
```yaml
faults:
  - type: docker
    action: kill
    container: app-worker-2
    when: during
    delay_s: 3
```

**O que quebra sem proteção:** com o assignor eager, todas as partições param; mensagens processadas mas não comitadas são reentregues a outra instância.

**Padrão correto:** idempotência no consumer (a reentrega vai acontecer); `partition.assignment.strategy=CooperativeStickyAssignor` (rebalance incremental); `group.instance.id` (static membership) para restart rápido não disparar rebalance; graceful shutdown (`instance-lifecycle.md`) para o container comitar o que concluiu antes de sair.

**Erro comum ao aplicar:** `AckMode.MANUAL_IMMEDIATE` com `ack` antes do efeito "para não reprocessar" (troca duplicata por perda); `session.timeout.ms` alto demais com static membership (instância morta segura partições por minutos).

**Como verificar:** invariante de efeito único após o kill; tempo sem consumo ≤ meta; nenhuma mensagem perdida (`select count(*) from processed_messages` = total publicado).

## Listener com várias chamadas remotas

Inbox não basta quando o efeito está em outro serviço: com rollback a reentrega repete as chamadas; sem rollback a mensagem conta como processada e o fluxo fica pela metade. O listener deve só gravar inbox + saga e terminar. Ver `consistency.md` "Falha no meio de um fluxo entre serviços".

## Resumo

| Falha | Injetor | Padrão | Erro comum |
|---|---|---|---|
| Broker fora | `docker pause/stop` kafka | outbox; `max.block.ms` curto e falha tratada | ignorar a exceção do `send()` |
| Duplicada | `kafka-publish repeat`, kill do consumer | inbox na mesma transação | dedupe em memória |
| Fora de ordem | `kafka-publish order: reverse` | chave por agregado + versão no evento | ordenar por timestamp |
| Poison | `kafka-publish` valor inválido | `ErrorHandlingDeserializer` + DLT + alerta | backoff infinito |
| Lag | Chaos Monkey no listener, `docker limit` | `max.poll.records` coerente, competing consumers, pause | `max.poll.interval.ms` gigante |
| Rebalance | `docker kill` de uma instância | idempotência + cooperative sticky + static membership | ack antes do efeito |
