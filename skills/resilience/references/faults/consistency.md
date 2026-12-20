# Falhas de consistência entre banco, eventos e serviços

Sem transação distribuída, toda operação que toca mais de um sistema (banco + Kafka, serviço A + serviço B) tem uma janela em que um lado mudou e o outro não. A falha aqui não gera erro HTTP: gera **estado divergente** que alguém descobre dias depois. Por isso todo cenário deste arquivo é verificado por invariante, não por taxa de erro. Concorrência e duplicidade de request estão em `business-rules.md`; a mecânica do Kafka em `messaging.md`.

## Dual write (banco + evento)

**Sintoma:** pedido existe e nenhum serviço downstream soube (evento perdido); ou serviço downstream processou um pedido que não existe no banco (evento fantasma). Aparece como "às vezes o e-mail não sai", "nota fiscal de pedido inexistente".

**Como injetar:** derrubar o broker no meio da carga (o `save` passa, o `send` falha), ou exceção depois do `send` e antes do commit (evento fantasma).
```yaml
faults:
  - type: docker
    action: stop
    container: kafka
    when: during
    delay_s: 2
load: {method: POST, path: /pedidos, body: {clienteId: c-1, valor: 100}, requests: 200, concurrency: 10, idempotency_key: unique}
invariants:
  - name: todo pedido tem evento publicado
    command: "docker exec consumer-db psql -U app -tAc \"select (select count(*) from pedido) - (select count(*) from pedido_recebido)\""
    expect: 0
```
Evento fantasma: Chaos Monkey com `exceptionsActive` no `@Repository` chamado depois do `send` dentro do `@Transactional`.

**O que quebra sem proteção:**
- `save` → `send` fora da transação: crash/broker fora entre os dois = evento perdido.
- `send` dentro do `@Transactional`: o evento sai antes do commit; rollback = evento fantasma. O consumer pode até ler o evento e consultar o pedido antes do commit (não encontra).
- `@TransactionalEventListener(AFTER_COMMIT)` publicando no Kafka: crash depois do commit = perdido.

**Padrão correto:** transactional outbox: evento gravado na tabela `outbox` na mesma transação do estado; relay (poller com `for update skip locked` ou Debezium/CDC) publica com a chave do agregado e marca `published_at` (`java-spring.md` §5, `templates/patterns/outbox/`). O consumer é idempotente, porque o relay publica pelo menos uma vez.

**Erro comum ao aplicar:** relay que marca `published_at` antes da confirmação do `send` (perde); relay sem ordenar por `id` por agregado (fora de ordem); várias instâncias do relay sem `skip locked` (publicação em dobro em massa); outbox sem limpeza (tabela cresce até a query do relay ficar lenta); confiar em transação Kafka para atomicidade com o banco (não existe, ver `business-rules.md` "Exactly-once ilusório").

**Como verificar:** invariantes "todo pedido tem evento" e "nenhum evento sem pedido" = 0 depois que o relay alcança (dê tempo: `command` com retry ou `sleep` antes do count); `select count(*) from outbox where published_at is null and created_at < now() - interval '1 minute'` = 0.

## Falha no meio de um fluxo entre serviços

**Sintoma:** pedido parado em `AGUARDANDO_PAGAMENTO` há horas; estoque reservado para pedido cancelado; cliente cobrado e pedido não confirmado. Nenhum alerta, porque nada deu 500.

**Como injetar:** matar o serviço do passo seguinte durante a carga (entre reserva de estoque e cobrança, por exemplo), ou deixá-lo devolvendo 503.
```yaml
faults:
  - type: docker
    action: kill
    container: pagamento-service
    when: during
    delay_s: 3
load: {method: POST, path: /pedidos, body: {clienteId: c-1, sku: A, qtd: 1, valor: 100}, requests: 100, concurrency: 5, idempotency_key: unique}
invariants:
  - name: nenhum pedido confirmado sem pagamento aprovado
    sql: "select count(*) from pedido p left join pagamento g on g.pedido_id = p.id and g.status = 'APROVADO' where p.status = 'CONFIRMADO' and g.id is null"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
  - name: nenhuma reserva presa em pedido cancelado
    sql: "select count(*) from reserva r join pedido p on p.id = r.pedido_id where p.status = 'CANCELADO' and r.status = 'ATIVA'"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 0
```

**O que quebra sem proteção:** orquestração em sequência de chamadas HTTP dentro de um método: exceção no passo 3 deixa os passos 1 e 2 aplicados; crash deixa sem registro de onde parou.

**Padrão correto:** saga com estados explícitos persistidos (`CRIADO → ESTOQUE_RESERVADO → PAGO → CONFIRMADO`, e `COMPENSANDO → CANCELADO`); cada passo e cada compensação idempotentes (chamada com idempotency key derivada de `sagaId + passo`); timeout de saga (job que encontra sagas paradas além do SLA e retoma ou compensa); orquestrada quando há mais de 3 passos ou decisões, coreografada quando é curta. Visão de negócio em `business-rules.md` "Fluxo parcial".

**Erro comum ao aplicar:** compensação que não é idempotente (estorno executado duas vezes); compensação que assume que o passo aconteceu (estornar cobrança que nunca existiu → erro → saga presa em `COMPENSANDO`); estado da saga só em memória; sem timeout (saga parada para sempre).

**Como verificar:** depois do kill e do restart, rodar o job de retomada (ou esperar) e checar: nenhum estado intermediário com idade > timeout (`select count(*) from saga where status not in ('CONFIRMADO','CANCELADO') and atualizado_em < now() - interval '5 minutes'` = 0) e as invariantes acima.

## Retry duplicando efeito entre serviços

**Sintoma:** duas cobranças, duas reservas, dois e-mails para uma única ação do usuário; correlaciona com timeouts no serviço chamado.

**Como injetar:** latência no serviço chamado maior que o read timeout de quem chama, com retry ativo: o primeiro request completa lá, o retry repete.
```yaml
faults:
  - type: toxic
    proxy: pagamento
    toxic: latency
    attributes: {latency: 1500}   # > read timeout de 1 s do cliente
invariants:
  - name: no máximo 1 cobrança por pedido
    sql: "select coalesce(max(c), 0) from (select count(*) c from cobranca group by pedido_id) t"
    dsn: postgresql://app:app@localhost:5433/pagamentos
    expect_max: 1
```

**O que quebra sem proteção:** `@Retry` no cliente de pagamento + POST sem idempotência = cobrança duplicada. Fica pior com retry em várias camadas (gateway + cliente + Feign retryer).

**Padrão correto:** idempotency key enviada pelo chamador e estável entre tentativas (derivada do pedido, não `UUID.randomUUID()` por tentativa), servidor com a resposta armazenada (`java-spring.md` §6); unique constraint de negócio (`unique(pedido_id)` em `cobranca`); retry em uma camada só.

**Erro comum ao aplicar:** gerar a chave dentro do método anotado com `@Retry` (cada tentativa gera uma nova); idempotência só no cliente; remover o retry e deixar o timeout gerar erro sem consulta de status (o cliente não sabe se cobrou).

**Como verificar:** a invariante acima; contagem de requisições no serviço chamado > 1 para o mesmo pedido com efeito = 1 prova que o retry aconteceu e foi absorvido.

## Estados intermediários implícitos

**Sintoma:** registros "meio prontos" impossíveis de distinguir de registros válidos: pedido com `pago = true` e `nota_emitida = false` — está processando ou falhou?

**Como injetar:** Chaos Monkey `killApplicationActive` (ou `docker kill`) durante o fluxo e inspeção do banco depois.
```yaml
faults:
  - type: docker
    action: kill
    container: app
    when: during
    delay_s: 2
```

**O que quebra sem proteção:** booleans espalhados não dizem onde o fluxo parou nem se ele está em andamento; o job de reparo não sabe o que fazer.

**Padrão correto:** máquina de estados explícita (enum + transições válidas), com `atualizado_em`; transição atômica condicional (`update pedido set status = 'PAGO' where id = :id and status = 'ESTOQUE_RESERVADO'`, checando linhas afetadas); estados `*_PENDENTE` e `FALHOU` em vez de ausência de dado.

**Erro comum ao aplicar:** enum sem validação de transição (qualquer estado vai para qualquer estado); estado intermediário sem dono que o retome.

**Como verificar:** invariante "todo registro está num estado terminal ou num intermediário com idade < timeout"; invariante "nenhuma transição inválida" via tabela de histórico de estados.

## Resumo

| Falha | Injetor | Padrão | Erro comum |
|---|---|---|---|
| Dual write | `docker stop` kafka durante; exceção após `send` | transactional outbox + relay + consumer idempotente | marcar publicado antes do ack; relay sem `skip locked` |
| Fluxo parcial entre serviços | `docker kill` do serviço do passo seguinte | saga com estados explícitos, compensação idempotente, timeout | compensação não idempotente; estado só em memória |
| Retry duplicando efeito | latência > read timeout + retry | idempotency key estável + unique de negócio | chave gerada por tentativa |
| Estado implícito | kill durante o fluxo | máquina de estados + transição condicional | enum sem validação de transição |
