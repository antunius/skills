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

**O que quebra sem proteção:** orquestração em sequência de chamadas HTTP dentro de um método: exceção no passo 3 deixa os passos 1 e 2 aplicados; crash deixa sem registro de onde parou. O scanner aponta como `RES-CONS-02`.

| Entrada | Falha no passo 7 de 10 | O que piora |
|---|---|---|
| Endpoint | passos 1–6 aplicados, cliente recebe 500 | o cliente refaz e os passos 1–6 rodam de novo |
| Consumer, inbox na mesma transação | rollback apaga também o registro da inbox | a reentrega repete os passos 1–6 (cobra de novo) |
| Consumer, inbox em outra transação | a mensagem já consta como processada | a reentrega é ignorada e o fluxo fica pela metade |
| Consumer, tentativas esgotadas | a mensagem vai para a DLT | os passos 1–6 continuam aplicados; reprocessar a DLT os repete |

A inbox protege efeitos **no mesmo banco**. Para chamadas remotas ela só pode proteger a criação da saga.

**Decida passo a passo, antes de escrever código.** Nem tudo precisa de saga:

| Pergunta sobre o passo | Resposta | O que usar |
|---|---|---|
| Está tudo no mesmo banco? | sim | uma transação local; saga não |
| É um efeito remoto só + gravação local? | sim | outbox, ou `PENDENTE` → chamada com chave → `CONCLUIDO`; saga não |
| Dá para desfazer? (reserva, bloqueio) | sim | passo compensável, **antes** do ponto sem volta |
| É o passo caro ou difícil de desfazer? (cobrança) | sim | ponto sem volta: depois dele só se anda para frente |
| Tem que terminar, e o destino não recusa? (entrega, nota) | sim | passo repetível, **depois** do ponto sem volta |
| O destino pode recusar de vez? | sim | nunca depois do ponto sem volta: valide ou pré-reserve antes |
| Não dá para desfazer e é acessório? (e-mail, push) | sim | outbox no último passo; falha dele não derruba o fluxo |

A ordem fica: compensáveis → ponto sem volta → repetíveis. Só reordenar os passos já elimina boa parte das compensações.

**Padrão correto:** saga com estados explícitos persistidos (`CRIADO → ESTOQUE_RESERVADO → PAGO → CONFIRMADO`, e `COMPENSANDO → CANCELADO`); cada passo e cada compensação idempotentes (chamada com idempotency key derivada de `sagaId + passo`); timeout de saga (job que encontra sagas paradas além do SLA e retoma ou compensa); orquestrada quando há mais de 3 passos ou decisões, coreografada quando é curta. O endpoint ou listener só grava pedido + saga (e inbox) numa transação e responde (202); um worker executa os passos. Código em `templates/patterns/saga/` e `java-spring.md` §5.1; visão de negócio em `business-rules.md` "Fluxo parcial"; cenários `saga-passo-falha.yaml` e `saga-crash-entre-passos.yaml`.

**Erro comum ao aplicar:** compensação que não é idempotente (estorno executado duas vezes); compensação que assume que o passo aconteceu (estornar cobrança que nunca existiu → erro → saga presa em `COMPENSANDO`); estado da saga só em memória; sem timeout (saga parada para sempre); `try/catch` que chama `compensar()` sem gravar estado (crash durante a compensação perde tudo); gravar o passo só depois da chamada (depois do crash ninguém sabe que ela saiu).

**Como verificar:** depois do kill e do restart, rodar o job de retomada (ou esperar) e checar: nenhum estado intermediário com idade > timeout (`select count(*) from saga where status not in ('CONCLUIDA','COMPENSADA') and criado_em < now() - interval '5 minutes'` = 0) e as invariantes acima.

## Resultado desconhecido e compensação que falha

**Sintoma:** cobrança feita e pedido cancelado; estorno em dobro; reserva que "ressuscita" depois do cancelamento; saga parada em `COMPENSANDO`.

**Como injetar:** resposta perdida: toxic `latency` ou `timeout` (`stream: downstream`) no proxy do parceiro, maior que o read timeout. Compensação com falha: WireMock 503 no endpoint de estorno/cancelamento junto com 422 no passo seguinte.
```yaml
faults:
  - {type: toxic, proxy: pagamento, toxic: timeout, stream: downstream, attributes: {timeout: 0}}   # aplica lá, a resposta não chega
```

**O que quebra sem proteção:** timeout tratado como "não aconteceu" (segue sem estornar, ou cobra de novo com outra chave); compensação executada uma vez e esquecida se falhar.

**Padrão correto:**
- Timeout e 5xx = **desconhecido**. Repita com a mesma chave, ou consulte o status pela chave. Só 4xx de negócio é "não aconteceu".
- Desistiu com resultado desconhecido: compense também esse passo, pela chave original.
- O destino aceita cancelar uma chave que nunca viu, e passa a recusá-la. Sem isso, a requisição original atrasada chega **depois** do cancelamento e aplica o efeito.
- Compensação não pode "falhar": repete com backoff e, esgotou, vira `INTERVENCAO` com alerta e dono.

**Erro comum ao aplicar:** compensar por um id que veio na resposta (na resposta perdida ele não existe); 401/403 tratado como recusa do negócio (credencial vencida cancela todos os pedidos); 409 "em processamento" tratado como recusa.

**Como verificar:** "cobrança de pedido cancelado tem estorno" = 0 pendências; "no máximo 1 estorno por cobrança"; `select count(*) from saga where status = 'INTERVENCAO'` com alerta.

## Chamada remota dentro da transação

**Sintoma:** com o parceiro lento, o serviço inteiro para com `Connection is not available` no Hikari; cobrança existe no parceiro e o pagamento não existe no banco.

**Como injetar:** latência no parceiro (`http-latencia.yaml`) com carga maior que o pool; e exceção depois da chamada, antes do commit (Chaos Monkey no `@Repository`).
```yaml
faults:
  - {type: toxic, proxy: pagamento, toxic: latency, attributes: {latency: 3000}}
```

**O que quebra sem proteção:** a conexão do banco fica presa durante o HTTP (pool de 10 ÷ 3 s = 3 requisições/s); o rollback desfaz o banco e não o parceiro. O scanner aponta como `RES-CONS-03`.

**Padrão correto:** três passos: transação curta grava `PENDENTE` com a chave → chamada fora da transação → transação curta grava o resultado. Um job resolve os `PENDENTE` antigos consultando ou repetindo pela chave. Se quem chama não precisa da resposta, outbox.

**Erro comum ao aplicar:** mover a chamada para um método privado `@Transactional(NOT_SUPPORTED)` da mesma classe (self-invocation: a anotação é ignorada); chamar em `AFTER_COMMIT` sem registro persistido (crash perde a chamada).

**Como verificar:** com o parceiro a 3 s, `hikaricp.connections.pending` = 0 e endpoints que não usam o parceiro mantêm o p99; invariante "nenhuma cobrança no parceiro sem registro local".

## Lote parcial (item 6 de 10 falha)

**Sintoma:** reprocessar o arquivo/lote duplica os primeiros itens; um item ruim impede os seguintes para sempre.

**Como injetar:** WireMock respondendo 422 só para um item (`bodyPatterns`), ou `docker kill` da app no meio do lote.
```yaml
faults:
  - {type: docker, action: kill, container: chaos-app, when: during, delay_s: 2}
```

**O que quebra sem proteção:** `for` com escrita remota: exceção no item 6 aborta 7–10, e refazer repete 1–5. O scanner aponta como `RES-CONS-04`. Em listener batch, a exceção sem índice reentrega o lote inteiro.

**Padrão correto:** uma linha de progresso por item (`PENDENTE/FEITO/FALHOU`) e chave idempotente por item (`loteId:itemId`); item ruim é isolado e o lote segue. Em listener batch, `BatchListenerFailedException` com o índice que falhou. Se os itens são independentes, publique uma mensagem por item.

**Erro comum ao aplicar:** chave por lote em vez de por item; uma transação para o lote todo; `continue` no catch sem gravar qual item falhou.

**Como verificar:** depois do kill e da retomada, efeitos = itens do lote, sem duplicata; com 1 item ruim, os outros 9 concluídos e 1 `FALHOU`.

## Erro engolido no meio do fluxo

**Sintoma:** pedido `CONFIRMADO` sem cobrança; o log tem o erro, o cliente recebeu 200.

**Como injetar:** parceiro devolvendo erro (WireMock) e checar o estado final, não o status HTTP.
```yaml
faults:
  - {type: wiremock, url: "http://localhost:8089", mapping_file: ../wiremock/mappings/saga-pagamento-recusado.json}
```

**O que quebra sem proteção:** `catch (Exception e) { log.error(...) }` (`RES-CONS-05`); `@Async` ou `CompletableFuture` sem ninguém lendo o resultado; fallback do circuit breaker que devolve um objeto de sucesso; passos em paralelo com `allOf` em que um falha e os outros já aplicaram.

**Padrão correto:** passo essencial propaga o erro ou grava `PENDENTE`/`FALHOU`. Passo acessório sai do fluxo (outbox). Passos paralelos são passos de saga: todo iniciado é concluído ou compensado.

**Erro comum ao aplicar:** trocar o catch por retry sem idempotência; relançar o erro de um e-mail e derrubar a venda.

**Como verificar:** invariante "nenhum `CONFIRMADO` sem pagamento `APROVADO`".

## Outros cenários de fluxo longo

Percorra esta lista no `audit` e no `fix` de todo fluxo com mais de um efeito externo.

| Cenário | O que quebra | Proteção | No template `saga/` |
|---|---|---|---|
| Duas instâncias pegam a mesma saga | passo em dobro | lease + token conferido a cada gravação + destino idempotente | sim |
| Cliente refaz o POST, ou o evento repete | duas sagas para um pedido | `unique (tipo, chave_negocio)` | sim |
| Usuário cancela com a saga andando | cancela e cobra ao mesmo tempo | o cancelamento é um pedido que o worker lê entre passos | sim, `solicitarCancelamento` |
| Parceiro fora por horas | reserva presa segurando estoque | prazo da saga: vencido antes do ponto sem volta, compensa | sim, `prazo` |
| Passo derruba a JVM (OOM) toda vez | reinício em laço | conta a tentativa antes de executar | sim |
| Deploy com sagas em andamento | passo renomeado ou removido fica órfão | novo tipo (`pedido-v2`), mantendo o antigo até esvaziar | parcial: tipo desconhecido é ignorado |
| Listener com 10 chamadas HTTP | estoura `max.poll.interval.ms`, rebalance e execução dupla | listener só grava a saga | sim |
| Outro fluxo lê o dado no meio | vende o que será devolvido | estado `PROCESSANDO`/`RESERVADO` visível, e quem lê o respeita | parcial: `pedido.status` |
| Preço ou estoque muda entre os passos | cobra valor diferente do pedido | congele os valores no payload ao iniciar | sim, `payload` |
| Reprocessar DLT dias depois | repete passos com chaves já expiradas no parceiro | unique de negócio no destino; TTL da chave > janela de reprocesso | não: é do destino |
| Parceiro responde 200 com erro no corpo, ou 202 | passo dado como concluído sem estar | valide o corpo; 202 = aguardar webhook/consulta | não: é do cliente HTTP |
| Webhook chega duplicado, fora de ordem ou antes da resposta | estado final sobrescrito | inbox + transição condicional (`where status = ...`) | não: ver `messaging.md` |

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
| Resultado desconhecido | toxic `timeout`/`latency` downstream | mesma chave, consulta, compensar o desconhecido | timeout = "não aconteceu" |
| Chamada remota na transação | latência + carga > pool | `PENDENTE` → chamada → resultado; outbox | self-invocation; `AFTER_COMMIT` sem registro |
| Lote parcial | 422 em um item; kill no meio | progresso e chave por item | chave por lote |
| Erro engolido | 503 no parceiro | propagar ou gravar `PENDENTE`; acessório no outbox | relançar erro de passo acessório |
| Retry duplicando efeito | latência > read timeout + retry | idempotency key estável + unique de negócio | chave gerada por tentativa |
| Estado implícito | kill durante o fluxo | máquina de estados + transição condicional | enum sem validação de transição |
