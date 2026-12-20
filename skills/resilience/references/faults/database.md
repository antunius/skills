# Falhas de banco de dados (PostgreSQL + HikariCP + JPA)

O banco é a dependência mais compartilhada do serviço: toda requisição disputa as mesmas `maximum-pool-size` conexões (padrão 10). Uma query lenta não afeta só quem a executa; ela segura uma conexão, e com 10 conexões presas todo o resto espera `connection-timeout` (padrão 30 s). Para injetar, coloque o Postgres atrás do Toxiproxy (`jdbc:postgresql://localhost:15432/app` no profile `chaos`) ou use `command` com `psql`.

## Query lenta

**Sintoma:** `hikaricp_connections_active` = máximo, `hikaricp_connections_pending` crescendo, `hikaricp_connections_usage_seconds` alto; p99 de rotas que só leem também sobe.

**Como injetar:** latência no proxy do Postgres (afeta todo round-trip), ou Chaos Monkey de latência só nos `@Repository`.
```yaml
faults:
  - type: chaos-monkey
    actuator: http://localhost:8080/actuator/chaosmonkey
    assaults: {level: 1, latencyActive: true, latencyRangeStart: 2000, latencyRangeEnd: 4000}
    watchers: {repository: true}
```

**O que quebra sem proteção:** sem `statement_timeout`, uma query ruim roda até terminar mesmo depois que o cliente HTTP desistiu; a conexão volta ao pool só no fim.

**Padrão correto:** limite em três níveis (`java-spring.md` §2): `statement_timeout` no Postgres (por URL/role), `spring.transaction.default-timeout` ou `@Transactional(timeout = …)` (o Spring aplica como query timeout no JDBC), e `connection-timeout` curto no Hikari (1–3 s). Orçamento: `connection-timeout + statement_timeout` < timeout de quem chama.

**Erro comum ao aplicar:** só `connection-timeout` (limita esperar a conexão, não a query); `statement_timeout` global baixo quebrando relatórios e migrations (use por role: `alter role app set statement_timeout = '5s'`, e outra role para batch).

**Como verificar:** nenhuma requisição acima do orçamento; `QueryTimeoutException` (SQLState `57014`) no log em vez de threads presas; pending volta a 0 após o `finally`.

## Pool esgotado (Hikari)

**Sintoma:** `SQLTransientConnectionException: HikariPool-1 - Connection is not available, request timed out after 30000ms`, que o Spring embrulha em `CannotCreateTransactionException`; `hikaricp_connections_timeout_total` subindo.

**Como injetar:** segurar conexões fora da app não esgota o Hikari; o que esgota é a app segurando. Combine latência no banco com carga acima do pool, ou um lock que trava as transações da app:
```yaml
faults:
  - type: command
    run: "psql postgresql://app:app@localhost:5432/app -c \"begin; lock table estoque in access exclusive mode; select pg_sleep(60); commit;\" &"
    undo: "psql postgresql://app:app@localhost:5432/app -c \"select pg_terminate_backend(pid) from pg_stat_activity where query like '%pg_sleep(60)%' and pid <> pg_backend_pid()\""
load: {method: POST, path: /reservas, body: {produtoId: 42, qtd: 1}, requests: 200, concurrency: 40}
```

**O que quebra sem proteção:** `@Transactional` abre a conexão no início do método; se o método também chama HTTP lento **dentro** da transação, a conexão fica presa pelo tempo da chamada externa. `spring.jpa.open-in-view=true` (padrão) segura a conexão até a view renderizar.

**Padrão correto:** nada de I/O remoto dentro de `@Transactional` (busque o frete antes, grave depois); `spring.jpa.open-in-view: false`; pool dimensionado pela fórmula de partida `conexões ≈ núcleos do banco × 2`, dividido pelo número de réplicas da app; bulkhead em volta das rotas pesadas **menor** que o pool (`patterns.md` Bulkhead).

**Erro comum ao aplicar:** aumentar `maximum-pool-size` para 100 (o Postgres degrada com conexões demais e `max_connections` estoura com N réplicas); bulkhead de 50 com pool de 10.

**Como verificar:** com o lock ativo, requisições falham em ≤ `connection-timeout` com 503, não 30 s; rotas que não tocam em `estoque` seguem no baseline; `max_p99_ms` coerente.

## Deadlock / falha de serialização

**Sintoma:** `CannotAcquireLockException` (SQLState `40P01`, deadlock) ou `40001` (serialization failure em `REPEATABLE READ`/`SERIALIZABLE`); log do Postgres com `deadlock detected`; erro esporádico que some ao repetir.

**Como injetar:** duas cargas concorrentes travando as mesmas linhas em ordem inversa (transferência A→B e B→A).
```yaml
faults:
  - type: command
    run: "for i in $(seq 200); do curl -s -o /dev/null -XPOST localhost:8080/transferencias -H 'Content-Type: application/json' -d '{\"de\":\"B\",\"para\":\"A\",\"valor\":1}' & done"
load: {method: POST, path: /transferencias, body: {de: A, para: B, valor: 1}, requests: 200, concurrency: 20}
```

**O que quebra sem proteção:** a vítima do deadlock vira 500; se o cliente refaz sem idempotência, a transferência pode ser aplicada duas vezes.

**Padrão correto:** (1) travar em ordem determinística (`select … where id in (:a, :b) order by id for update`) elimina a maioria; (2) retry da **transação inteira** em `PessimisticLockingFailureException` (superclasse de `CannotAcquireLockException`), com a anotação de retry **fora** do `@Transactional` e backoff curto com jitter (`java-spring.md` §7).

**Erro comum ao aplicar:** `@Retryable` e `@Transactional` no mesmo método sem garantir a ordem dos proxies (o retry roda dentro da transação já marcada rollback-only); retry em `TransientDataAccessException` inteiro (inclui `QueryTimeoutException`, repetindo query lenta).

**Como verificar:** `max_error_rate` ≈ 0; invariante de soma (`select sum(saldo) from conta` = total inicial), porque deadlock mal tratado + retry duplica lançamento.

## Failover do primário

**Sintoma:** erros por 10–60 s: `PSQLException: An I/O error occurred`, `Connection refused`, depois `cannot execute INSERT in a read-only transaction` (SQLState `25006`) se conexões antigas apontam para o ex-primário rebaixado.

**Como injetar:** reiniciar o contêiner do banco durante a carga (aproxima o corte do failover), ou `reset_peer` em todas as conexões.
```yaml
faults:
  - type: docker
    action: restart
    container: postgres
    when: during
    delay_s: 5
```

**O que quebra sem proteção:** o Hikari descarta conexões quebradas por SQLState `08xxx`, mas não por `25006`: conexões para o nó rebaixado continuam no pool até `max-lifetime` (30 min padrão).

**Padrão correto:** URL com múltiplos hosts e `targetServerType=primary` (`jdbc:postgresql://db1,db2/app?targetServerType=primary`) ou endpoint de escrita que muda no failover (RDS/Patroni); `max-lifetime` menor que o timeout de idle de LB/proxy e `keepalive-time` (ex.: 60 s); `exceptionOverrideClassName` para expulsar conexões em `25006`; retry curto só em operação idempotente; readiness com `db` para tirar o pod do balanceador enquanto não reconecta (`java-spring.md` §8).

**Erro comum ao aplicar:** retry de escrita sem idempotência durante o failover (o commit pode ter acontecido antes da conexão cair); liveness com `db` (todos os pods reiniciam juntos).

**Como verificar:** janela de erro ≤ meta (ex.: 30 s); depois disso erro 0; invariante "nenhuma escrita duplicada" (count por chave de negócio); pods não reiniciaram (`docker inspect … RestartCount`).

## Conexão caída (rede/idle)

**Sintoma:** primeiro request depois de um período ocioso falha com `Connection reset`/`This connection has been closed`; erro raro e aleatório.

**Como injetar:** `reset_peer` parcial no proxy do Postgres.
```yaml
faults:
  - type: toxic
    proxy: postgres
    toxic: reset_peer
    toxicity: 0.2
    attributes: {timeout: 100}
```

**O que quebra sem proteção:** conexões mortas no pool são entregues à app; cada uma vira um 500.

**Padrão correto:** `max-lifetime` abaixo de qualquer idle timeout no caminho (firewall, PgBouncer, LB), `keepalive-time` ativo; o Hikari valida com `isValid()` (JDBC4) quando a conexão ficou ociosa, sem `connection-test-query`.

**Erro comum ao aplicar:** `connection-test-query: select 1` em driver JDBC4 (custo extra sem ganho); retry genérico em `DataAccessException` escondendo o problema.

**Como verificar:** erro < 1% com 20% de resets; nenhum erro na primeira requisição após `hold_s` ocioso.

## Réplica atrasada (replication lag)

**Sintoma:** usuário cria algo e não vê na tela seguinte; "pedido não encontrado" logo após o 201; bugs que não reproduzem localmente.

**Como injetar:** pausar o replay da réplica.
```yaml
faults:
  - type: command
    run: "psql postgresql://app:app@localhost:5433/app -c 'select pg_wal_replay_pause()'"
    undo: "psql postgresql://app:app@localhost:5433/app -c 'select pg_wal_replay_resume()'"
```

**O que quebra sem proteção:** leituras roteadas para a réplica (`AbstractRoutingDataSource` por `readOnly`) logo depois da escrita retornam 404/estado antigo; pior: decisão de negócio tomada em cima de dado velho (checar saldo na réplica e debitar no primário).

**Padrão correto:** read-your-writes: leitura que decide escrita vai ao primário (na mesma transação de escrita); leitura logo após escrita do mesmo usuário vai ao primário por uma janela curta ou até a réplica alcançar o LSN da escrita; réplica só para leitura tolerante a atraso (listagens, relatórios).

**Erro comum ao aplicar:** `@Transactional(readOnly = true)` em método que lê para decidir e depois chama outro bean que escreve; roteamento sem `LazyConnectionDataSourceProxy` (a conexão é escolhida antes de o `readOnly` ser conhecido).

**Como verificar:** cenário com POST seguido de GET do mesmo recurso; invariante `http: GET …/pedidos/p-1` com `json_path: status` existindo logo após a criação.

## Resumo

| Falha | Injetor | Padrão | Erro comum |
|---|---|---|---|
| Query lenta | Chaos Monkey `repository` / toxic `latency` | `statement_timeout` + timeout de transação + `connection-timeout` | só timeout do pool |
| Pool esgotado | lock via `psql` + carga | sem I/O remoto na transação, `open-in-view: false`, pool + bulkhead | pool gigante |
| Deadlock / serialização | carga em ordem inversa | ordem de lock + retry da transação inteira | retry dentro da transação |
| Failover | `docker restart` durante | multi-host `targetServerType`, `max-lifetime`, readiness | liveness com db |
| Conexão caída | toxic `reset_peer` parcial | `max-lifetime` < idle timeout, keepalive | `connection-test-query` desnecessária |
| Réplica atrasada | `pg_wal_replay_pause()` | read-your-writes, decisão no primário | `readOnly` em fluxo que decide escrita |
