# Regras de negócio sob falha

A falha técnica só importa pelo que faz com o negócio. Um retry, um duplo clique, uma reentrega do Kafka ou duas requisições simultâneas devolvem 200 e deixam o estado errado: cliente cobrado duas vezes, estoque negativo, saldo que não bate com os lançamentos. Nada disso aparece em taxa de erro. Por isso todo cenário deste arquivo **declara invariantes** (`invariants:` do cenário, `experiments.md` §2) e a hipótese só é confirmada se elas valerem depois da carga e do desfazer.

Como escrever uma invariante boa:

| Regra | Exemplo |
|---|---|
| Conta o estado, não a resposta | `select count(*) from cobranca where pedido_id = 'p-1'` = 1, não "todas as respostas 201" |
| Usa uma chave fixa da carga | o `body` do cenário usa `pedidoId: p-1` para dar para consultar depois |
| Checa conservação, não só limite | `estoque + reservas = estoque inicial` pega lost update que não fica negativo |
| Roda depois que o assíncrono alcança | consumer/relay: `command` com espera (`sleep 5; psql …`) |
| Começa de um estado conhecido | `command` de setup no início de `faults` (sem `undo`) que reseta as linhas da chave usada |

## Request duplicado (duplo clique, retry do cliente, retry do gateway)

**Sintoma:** dois pedidos/cobranças/transferências idênticos com segundos de diferença; reclamação "cobrou duas vezes"; correlação com timeouts no app mobile ou com retries do gateway/ingress.

**Como injetar:** a própria carga: o mesmo POST N vezes em paralelo. Rode duas vezes: `idempotency_key: none` (o antes, mostra o problema) e `idempotency_key: same` (o depois).
```yaml
faults: []
load:
  method: POST
  path: /pedidos
  headers: {Content-Type: application/json}
  body: {clienteId: c-1, carrinhoId: car-77, valor: 100}
  requests: 20
  concurrency: 20
  idempotency_key: same
assertions:
  expect_status: [200, 201, 409]
invariants:
  - name: um pedido por carrinho
    sql: "select count(*) from pedido where carrinho_id = 'car-77'"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 1
```

**O que quebra sem proteção:** 20 pedidos. Com "check-then-act" (`if (!repo.existsByCarrinhoId(id)) repo.save(...)`), as 20 threads leem "não existe" antes de qualquer uma gravar: ainda 20 (ou 2–5, o que é pior porque parece raro).

**Padrão correto:** duas camadas complementares (`java-spring.md` §6, `templates/patterns/idempotency/`):
1. **Idempotency-Key com a resposta armazenada.** Tabela `idempotency_key(key pk, request_hash, status, response_status, response_body, created_at)`. O `insert … on conflict do nothing` (ou o `DataIntegrityViolationException` da PK) é a trava. Em conflito: mesmo hash + `DONE` → devolve a resposta guardada (mesmo status e corpo); mesmo hash + `IN_PROGRESS` → 409 com `Retry-After`; hash diferente → 422. TTL de 24 h com limpeza.
2. **Unique constraint na chave natural** (`unique(carrinho_id)` em `pedido`, `unique(pedido_id)` em `cobranca`). Pega o que a chave não pega: cliente que não manda a chave, ou manda uma nova por tentativa.

Duas formas de posicionar o registro da chave, escolha consciente:
- **Mesma transação do efeito:** o segundo insert com a mesma PK **espera** o primeiro commitar (o Postgres bloqueia no índice único) e então recebe o conflito e lê `DONE`. Simples e atômico; segura conexão enquanto espera.
- **Transação própria antes do efeito:** libera rápido com 409, mas um crash deixa `IN_PROGRESS` para sempre: precisa de `locked_until` (lease) e de retomada.

**Erro comum ao aplicar:** checar "já existe?" e depois inserir (race); guardar a chave sem guardar a resposta (o retry recebe 409/erro em vez do pedido criado, e o cliente cria outro); aceitar a mesma chave com payload diferente; chave sem TTL; chave por usuário mas sem escopo (`key` sozinho como PK permite que um cliente colida com outro — use `(cliente_id, key)`); dedupe em memória/Redis sem persistir junto do efeito.

**Como verificar:** com `same`: invariante = 1 e todas as respostas 2xx devolvem o mesmo `id`; com `none`: invariante = 1 pela unique de negócio (as outras recebem 409/422 tratado, não 500). Teste de integração com `CountDownLatch` (`java-spring.md` §10).

## Timeout do cliente com sucesso no servidor

**Sintoma:** o cliente recebe timeout, refaz, e a operação acontece duas vezes; ou o cliente mostra "falhou" e o cliente final foi cobrado. É o caso mais traiçoeiro porque cada lado "fez o certo".

**Como injetar:** coloque a **app** atrás de um proxy do Toxiproxy (`app`, ouvindo em 18080) e atrase só a resposta: a requisição chega, o servidor commita, a resposta demora mais que o timeout do cliente, que refaz.
```yaml
target: http://localhost:18080          # app via proxy "app" do Toxiproxy
faults:
  - type: toxic
    proxy: app
    toxic: latency
    stream: downstream                  # só a resposta atrasa; o efeito já aconteceu
    attributes: {latency: 3000}
load:
  method: POST
  path: /pagamentos
  body: {pedidoId: p-9, valor: 100}
  requests: 5
  concurrency: 1
  client_timeout_s: 1
  retries: 2
  idempotency_key: same                 # compare com none
assertions:
  max_error_rate: 1.0                   # o cliente vai ver timeout; o que importa é a invariante
invariants:
  - name: uma cobrança para p-9
    sql: "select count(*) from cobranca where pedido_id = 'p-9'"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 1
```

**O que quebra sem proteção:** cada tentativa cria uma cobrança (até 15 aqui). Remover o retry não resolve: o cliente fica sem saber se pagou e o usuário clica de novo.

**Padrão correto:** idempotência no servidor (seção anterior) + chave **estável entre tentativas** gerada antes do primeiro envio; do lado do cliente, ao receber timeout, refazer com a **mesma** chave (seguro) ou consultar o status (`GET /pagamentos?pedidoId=p-9`) antes de decidir. Servidor que recebe deadline (`overload.md` "Timeouts propagados") não começa efeito novo quando o deadline já passou.

**Erro comum ao aplicar:** retry cego numa operação que já foi feita; gerar `UUID.randomUUID()` como chave dentro do método com `@Retry` (cada tentativa é "nova"); tratar timeout como falha definitiva e marcar o pedido como `FALHOU` (o pagamento existe); timeout do cliente menor que o p99 normal do servidor (gera o cenário sozinho, todo dia).

**Como verificar:** invariante = 1 com `same`; com `none` deve aparecer > 1 no "antes" (prova que o cenário reproduz); a resposta da segunda tentativa que conseguir passar é idêntica à primeira.

## Mensagem Kafka reentregue

**Sintoma:** saldo maior que a soma dos lançamentos; e-mail/push duplicado; estoque baixado em dobro, sempre perto de deploy, restart ou rebalance.

**Como injetar:** reentrega real (matar o consumer no meio do lote; ao voltar, a partição entrega de novo desde o último offset comitado) ou republicar o mesmo evento.
```yaml
faults:
  - type: kafka-publish
    broker: localhost:9092
    topic: pagamentos
    via: docker:kafka
    messages:
      - {key: conta-1, value: '{"eventId":"e-1","contaId":"conta-1","valor":100}'}
      - {key: conta-1, value: '{"eventId":"e-2","contaId":"conta-1","valor":50}'}
    repeat: 2
  - type: docker
    action: kill
    container: app-worker
    when: during
    delay_s: 1
invariants:
  - name: saldo = soma dos lançamentos
    sql: "select count(*) from conta c where c.saldo <> (select coalesce(sum(l.valor), 0) from lancamento l where l.conta_id = c.id)"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
  - name: cada evento aplicado uma vez
    sql: "select count(*) - count(distinct event_id) from lancamento"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
```

**O que quebra sem proteção:** listener com `conta.setSaldo(conta.getSaldo() + valor)` aplica a cada entrega.

**Padrão correto:** idempotent consumer: `processed_messages(event_id unique)` (ou `unique(event_id)` na própria tabela do efeito, como `lancamento`) gravado **na mesma transação** do efeito, com o offset comitado pelo container depois do listener (`java-spring.md` §4, `templates/patterns/inbox/`). Melhor ainda quando o modelo é naturalmente idempotente: ledger (insere lançamento único por evento, saldo derivado) em vez de incremento; upsert por chave; update condicional por estado.

**Erro comum ao aplicar:** dedupe em memória ou Redis com TTL; commit do offset antes do efeito (`AckMode.MANUAL_IMMEDIATE` com `ack.acknowledge()` no começo, `enable.auto.commit: true`); `saldo = saldo + x` sem dedupe; registro de processado em transação separada do efeito (crash entre os dois duplica ou perde); `eventId` ausente do evento (o consumer gera um aleatório e nunca deduplica); deduplicar por `offset` (republicação via outbox gera offset novo para o mesmo evento).

**Como verificar:** as duas invariantes acima; total de `processed_messages` = número de `eventId` distintos publicados.

## Eventos fora de ordem

**Sintoma:** estado final regride: pedido cancelado aparece como pago, preço antigo sobrescreve o novo; não reproduz sob carga baixa.

**Como injetar:** publicar v2 antes de v1 (`order: reverse`), ou o mesmo agregado com chaves diferentes (vão para partições diferentes e são consumidas em paralelo).
```yaml
faults:
  - type: kafka-publish
    broker: localhost:9092
    topic: pedido-status
    via: docker:kafka
    messages:
      - {key: p-1, value: '{"eventId":"e-1","pedidoId":"p-1","status":"PAGO","versao":2}'}
      - {key: p-1, value: '{"eventId":"e-2","pedidoId":"p-1","status":"CANCELADO","versao":3}'}
    order: reverse
invariants:
  - name: estado final é o da maior versão
    sql: "select count(*) from pedido where id = 'p-1' and status = 'CANCELADO' and versao = 3"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 1
```

**O que quebra sem proteção:** "último que chegou vence".

**Padrão correto:** chave de partição = id do agregado (ordem garantida na partição, `messaging.md`); **versão ou sequence no evento**, atribuída por quem é dono do agregado. Depois, depende do tipo de evento:
- **Evento de estado** (carrega o estado completo): aplique só se for mais novo e descarte o obsoleto: `update pedido set status = :s, versao = :v where id = :id and versao < :v`.
- **Evento delta** (`+50`, `item adicionado`): precisa de todos, em ordem. Se chegou `seq = n + 2` e o último aplicado é `n`, estacione (tabela de pendentes ou retry topic) até o `n + 1` chegar.
- **Transição de estado**: valide a transição (`where status in (:anterioresValidos)`); transição inválida vai para análise, não sobrescreve.

**Erro comum ao aplicar:** confiar no timestamp do evento (relógios de produtores diferentes, `network-infra.md` "Clock skew"); aplicar o "último que chegou"; versão gerada pelo consumer; descartar delta "obsoleto" (perde dinheiro).

**Como verificar:** a invariante acima; para deltas, saldo final igual à soma independente da ordem de publicação.

## Atualização concorrente (lost update, oversell)

**Sintoma:** vendemos 52 unidades de um item com estoque 50; contador de reservas não bate com o estoque; edição de um usuário "some" depois que outro salvou.

**Como injetar:** N requisições concorrentes no mesmo recurso. Estoque inicial 50, 100 tentativas de reservar 1.
```yaml
faults:
  - type: command
    run: "psql postgresql://app:app@localhost:5432/app -c \"delete from reserva where produto_id = 42; update estoque set quantidade = 50 where produto_id = 42\""
load:
  method: POST
  path: /produtos/42/reservas
  body: {qtd: 1}
  requests: 100
  concurrency: 50
  idempotency_key: unique
assertions:
  expect_status: [201, 409]
invariants:
  - name: estoque nunca negativo
    sql: "select quantidade from estoque where produto_id = 42"
    dsn: postgresql://app:app@localhost:5432/app
    expect_min: 0
  - name: conservação (estoque + reservas = 50)
    sql: "select (select quantidade from estoque where produto_id = 42) + (select count(*) from reserva where produto_id = 42)"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 50
```

**O que quebra sem proteção:** `findById` → `setQuantidade(q - 1)` → `save` em `READ COMMITTED` (padrão do Postgres): duas transações leem 10, ambas gravam 9; uma reserva foi criada sem baixar estoque (a conservação quebra mesmo sem ficar negativo). `synchronized` não ajuda com 2 réplicas.

**Padrão correto** (`java-spring.md` §7):
- **Update condicional atômico** quando a regra cabe numa expressão: `update estoque set quantidade = quantidade - :q where produto_id = :id and quantidade >= :q`; 0 linhas = insuficiente (409). Sem leitura prévia, sem retry.
- **`@Version` (optimistic lock) + retry** quando a regra precisa da entidade carregada; retry de `ObjectOptimisticLockingFailureException` **fora** da transação, poucas tentativas com jitter; esgotou → 409.
- **Lock pessimista** (`@Lock(PESSIMISTIC_WRITE)` + `jakarta.persistence.lock.timeout`) só para contenção alta num registro quente, com timeout e ordem de lock.
- **Lost update entre usuários (edição):** a versão vai ao cliente (`ETag`) e volta (`If-Match`); divergiu → 412.

**Erro comum ao aplicar:** `findById` → altera → `save` sem versão; `@Version` sem tratar o conflito (vira 500); montar a entidade a partir do DTO com `version` nulo e chamar `save` (o `merge` sobrescreve sem checar); retry do conflito dentro da transação que já falhou; subir isolamento para `SERIALIZABLE` sem retry de `40001`.

**Como verificar:** as duas invariantes; número de 201 = 50 exatamente; teste de integração com `CountDownLatch` asserindo a conservação.

## Fluxo parcial entre serviços (saga parcial)

**Sintoma:** cliente cobrado e pedido não confirmado; estoque reservado para pedido que nunca vai sair; atendimento resolvendo "na mão".

**Como injetar:** matar o serviço entre passos da saga (`consistency.md` "Falha no meio de um fluxo"), ou fazê-lo responder 503 no passo de compensação para testar a compensação sob falha.
```yaml
faults:
  - type: docker
    action: kill
    container: estoque-service
    when: during
    delay_s: 2
invariants:
  - name: cobrança sem pedido confirmado tem estorno
    sql: "select count(*) from cobranca c join pedido p on p.id = c.pedido_id where p.status = 'CANCELADO' and c.status = 'APROVADA'"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
```

**O que quebra sem proteção:** passos aplicados sem compensação; ou compensação aplicada duas vezes (estorno em dobro) quando é refeita após crash.

**Padrão correto:** saga com estados explícitos e compensação idempotente (detalhe técnico, decisão por passo e outros cenários em `consistency.md`; código em `templates/patterns/saga/`). Do ponto de vista do negócio, decida e escreva: qual passo é o **ponto sem volta** (depois dele só se segue em frente, com retry até conseguir); o que o usuário vê nos estados intermediários (`PROCESSANDO`, não `CONFIRMADO`); qual o timeout de cada estado e quem é avisado; compensação semântica (estorno, cancelamento de reserva) em vez de "desfazer" que apaga histórico.

**Erro comum ao aplicar:** compensação que não é idempotente; estado "fantasma" (pedido `CONFIRMADO` antes do pagamento aprovar, para "melhorar a UX"); compensar um passo que não aconteceu; e-mail de confirmação disparado antes do ponto sem volta.

**Como verificar:** a invariante acima + "nenhuma saga em estado intermediário além do timeout" + "estorno no máximo 1 por cobrança".

## Exactly-once ilusório

**Sintoma:** o time ligou "exactly-once" e ainda assim há duplicatas no banco ou chamadas HTTP repetidas.

**Como injetar:** duplicata + crash no meio do processamento (as duas seções acima juntas): `kafka-publish` com `repeat: 2` e `docker kill` do consumer com `when: during`.

**O que quebra sem proteção:** a expectativa. O que cada mecanismo garante:

| Mecanismo | Garante | Não garante |
|---|---|---|
| `enable.idempotence=true` (producer) | retry do producer não duplica no broker | reentrega ao consumer; duplicata do relay/outbox |
| Transações Kafka (`spring.kafka.producer.transaction-id-prefix`) + consumer `isolation.level: read_committed` | read-process-write **só dentro do Kafka**: offset e mensagens de saída comitam juntos | gravação no banco, chamada HTTP, e-mail feitos no listener (executam de novo no abort/reentrega) |
| `@Transactional` no listener com DataSource + Kafka | sincronização best-effort (um commit depois do outro) | atomicidade: crash entre os dois commits = duplicata ou perda |

**Padrão correto:** use transações Kafka quando o efeito é só produzir em outro tópico (stream processing). Para qualquer efeito externo, idempotência: inbox na mesma transação do banco, idempotency key na chamada HTTP derivada do `eventId`.

**Erro comum ao aplicar:** achar que `enable.idempotence` resolve a duplicata no consumer; ligar transações no producer e esquecer `read_committed` nos consumidores (leem mensagens de transações abortadas); usar `ChainedKafkaTransactionManager` (depreciado) como se fosse 2PC.

**Como verificar:** as invariantes de "Mensagem Kafka reentregue" com o crash ativo; contagem de chamadas no WireMock por `eventId` > 1 com efeito = 1 no fornecedor (idempotency key funcionando).

## Fallback que finge sucesso

**Sintoma:** pedidos `CONFIRMADO` sem pagamento, descobertos na conciliação; estoque "disponível" vindo de cache para item esgotado.

**Como injetar:** derrubar a dependência crítica com o CB e o fallback ativos.
```yaml
faults:
  - type: proxy-down
    proxy: pagamento
invariants:
  - name: nenhum pedido confirmado sem pagamento aprovado
    sql: "select count(*) from pedido p where p.status = 'CONFIRMADO' and not exists (select 1 from pagamento g where g.pedido_id = p.id and g.status = 'APROVADO')"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
```

**O que quebra sem proteção:** `fallbackMethod` que devolve `Pagamento.aprovado()` para "não perder venda".

**Padrão correto:** degradação explícita: aceitar o pedido como `PAGAMENTO_PENDENTE` e processar quando a dependência voltar (com idempotência), ou 503 claro. A decisão de qual degradação é aceitável é do negócio: registre-a no relatório como pendência se não estiver decidida.

**Erro comum ao aplicar:** fallback em `Throwable`; fallback que retorna `null` e o chamador interpreta como "ok".

**Como verificar:** a invariante acima; pedidos `PAGAMENTO_PENDENTE` são reprocessados até 0 depois do `finally`.

## Resumo

| Falha | Como injetar | Padrão correto | Erro comum |
|---|---|---|---|
| Request duplicado | `load.idempotency_key: same/none`, concorrência alta | Idempotency-Key com resposta armazenada + unique na chave natural | check-then-act; chave sem resposta; sem TTL |
| Timeout com sucesso no servidor | toxic `latency` downstream na app + `client_timeout_s` + `retries` | idempotência no servidor + chave estável + consulta de status | retry cego; chave nova por tentativa |
| Reentrega Kafka | `kafka-publish repeat` + `docker kill` do consumer | inbox/unique `event_id` na mesma transação; ledger/upsert | dedupe em memória; offset antes do efeito |
| Fora de ordem | `kafka-publish order: reverse`, chaves diferentes | chave por agregado + versão; descartar obsoleto; estacionar delta | timestamp; último que chegou |
| Lost update / oversell | carga concorrente no mesmo recurso | update condicional; `@Version` + retry; `If-Match` | `findById` → `save` sem versão |
| Saga parcial | `docker kill` entre passos | estados explícitos, compensação idempotente, ponto sem volta | compensação não idempotente; estado fantasma |
| Exactly-once ilusório | duplicata + crash | transações Kafka só Kafka→Kafka; idempotência para o resto | `enable.idempotence` "resolve" |
| Fallback que finge sucesso | `proxy-down` com CB + fallback | estado pendente ou 503 explícito | `Pagamento.aprovado()` no fallback |
