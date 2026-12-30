# Database failures (PostgreSQL + HikariCP + JPA)

The database is the service's most shared dependency: every request competes for the same `maximum-pool-size` connections (default 10). A slow query does not affect only whoever runs it; it holds a connection, and with 10 connections stuck everything else waits for `connection-timeout` (default 30 s). To inject, put Postgres behind Toxiproxy (`jdbc:postgresql://localhost:15432/app` in the `chaos` profile) or use `command` with `psql`.

## Slow query

**Symptom:** `hikaricp_connections_active` = maximum, `hikaricp_connections_pending` growing, high `hikaricp_connections_usage_seconds`; p99 of read-only routes rises too.

**How to inject:** latency on the Postgres proxy (affects every round trip), or Chaos Monkey latency only on the `@Repository` beans.
```yaml
faults:
  - type: chaos-monkey
    actuator: http://localhost:8080/actuator/chaosmonkey
    assaults: {level: 1, latencyActive: true, latencyRangeStart: 2000, latencyRangeEnd: 4000}
    watchers: {repository: true}
```

**What breaks without protection:** without `statement_timeout`, a bad query runs to the end even after the HTTP client has given up; the connection only returns to the pool at the end.

**Correct pattern:** a limit at three levels (`java-spring.md` §2): `statement_timeout` in Postgres (by URL/role), `spring.transaction.default-timeout` or `@Transactional(timeout = …)` (Spring applies it as a query timeout in JDBC), and a short `connection-timeout` in Hikari (1–3 s). Budget: `connection-timeout + statement_timeout` < caller's timeout.

**Common mistake when applying it:** `connection-timeout` only (it limits waiting for the connection, not the query); a low global `statement_timeout` breaking reports and migrations (use it per role: `alter role app set statement_timeout = '5s'`, and another role for batch).

**How to verify:** no request above the budget; `QueryTimeoutException` (SQLState `57014`) in the log instead of stuck threads; pending returns to 0 after `finally`.

## Missing index

**Symptom:** a query that was fast at launch gets slower as the table grows, until it becomes the "Slow query" above: p99 rising over weeks with the same traffic, `seq_scan` and `seq_tup_read` growing in `pg_stat_user_tables`, pool busy, then timeouts on routes that do not use that table. The scan points it out as `RES-DB-03`.

**How to inject:** data volume, not latency. Fill the table with a production-like number of rows and distribution (`insert into orders … select … from generate_series(1, 1000000)`, then `analyze orders`) and run the same load.

**What breaks without protection:** each call reads the whole table; `statement_timeout` protects the pool, but turns the slow query into an error. An `update`/`delete` without an index, and deleting a parent row whose foreign key has none, can be worse; it depends on the database:

| | PostgreSQL | MySQL / MariaDB (InnoDB) | Oracle |
|---|---|---|---|
| Foreign key without an index | not created for you; deleting the parent row reads the whole child table (scan: low) | InnoDB creates it. MySQL before 9.0 ignores a `references` written in the column: no constraint and no index, and the scan does not notice | not created for you; deleting the parent row or changing its key locks the whole child table against writes during that change (scan: medium) |
| `update`/`delete` without an index | locks only the rows it changes | locks every row it reads until the transaction ends, in the default `repeatable read`; `read committed` releases the ones that do not match | locks only the rows it changes |
| Create it without blocking writes | `create index concurrently …`, outside a transaction | `create index … algorithm=inplace lock=none`: fails instead of blocking if it cannot; not for `fulltext`/`spatial` | `create index … online`. The licensing table lists online index *rebuild* as Enterprise Edition only, and Standard Edition is reported to refuse the online build too (`ORA-00439`): test it on your edition; without it, a maintenance window |
| Timeout of the statement | `statement_timeout` (ms), at the server | `socketTimeout` in the URL (ms, default 0 = none) | `oracle.jdbc.ReadTimeout` in `spring.datasource.hikari.data-source-properties` (ms, default none) |

`socketTimeout` and `oracle.jdbc.ReadTimeout` limit each read from the network: the driver gives up on the connection, and the statement may go on at the server. Keep them above the query timeout (`spring.transaction.default-timeout`, `@Transactional(timeout = …)`), which asks the server to cancel. `max_execution_time` in MySQL covers only `select`.

Not verified by the scan: a table whose DDL runs from a string (`execute immediate` in PL/SQL, `prepare … from` in MySQL). When it does not know the database, a foreign key without an index is low, with low confidence; so is a query that filters by a foreign key when the service uses MySQL and another relational database. Limit: for a foreign key with several columns, only an index that starts with the first one counts; in Oracle, one with the same columns in another order may serve too. In a query with several tables, one table with an index that serves the filter is enough to say nothing about the others (except by the `on` or an `is null` of the optional side of a `left join`): check the plan (`explain`) of the joins that matter. Not read: criteria and QueryDSL, SQL built with variables, joins to a subquery, a CTE or a function; and an outer filter is reported even when the query could enter by its `exists (…)`.

Sources: MySQL ([online DDL](https://dev.mysql.com/doc/refman/8.4/en/innodb-online-ddl-operations.html), [locks](https://dev.mysql.com/doc/refman/8.4/en/innodb-transaction-isolation-levels.html), [foreign keys](https://dev.mysql.com/doc/refman/8.4/en/create-table-foreign-keys.html), [9.0 notes](https://dev.mysql.com/doc/relnotes/mysql/9.7/en/news-9-0-0.html), [driver](https://dev.mysql.com/doc/connector-j/en/connector-j-connp-props-networking.html)); Oracle ([locks and foreign keys](https://docs.oracle.com/en/database/oracle/oracle-database/19/cncpt/data-concurrency-and-consistency.html), [`online`](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/CREATE-INDEX.html), [editions](https://docs.oracle.com/en/database/oracle/oracle-database/19/dblic/Licensing-Information.html)).

**Correct pattern:** an index that starts with the columns compared by equality, then the range or sort column: `where customer_id = ? and created_at > ?` → `(customer_id, created_at)`. A rare value in a column with few values (`status = 'DUE'`) → in Postgres, a partial index `… where status = 'DUE'`; in Oracle, a function-based index on `case when status = 'DUE' then 1 end`, with the same expression in the query; MySQL has no partial index. `lower(email) = ?` → an index on `lower(email)` (in MySQL, with double parentheses: `create index i on t ((lower(email)))`); `IgnoreCase` in Spring Data generates `upper(...)`. In production, create it without blocking writes (table above), in a migration of its own; in Postgres, `concurrently` runs outside a transaction (Flyway: `executeInTransaction=false` in the `.sql.conf` file).

**Common mistake when applying it:** `@Index` on the entity with Flyway/Liquibase (it only creates something with `ddl-auto`); a plain `create index` on a large table (blocks writes until it ends); one index per column instead of one for the query; an index for every finding (each one makes writes slower, and a small table does not need it); not checking for an `invalid` index after a `concurrently` that failed.

**How to verify:** in Postgres, `explain (analyze, buffers)` on the table with volume: `Seq Scan` with a high `Rows Removed by Filter` before, `Index Scan` after; same load, before/after p99. In MySQL, `explain` goes from `type: ALL` to `ref`/`range`; in Oracle, from `TABLE ACCESS FULL` to `INDEX RANGE SCAN`. On an almost empty table the planner chooses `Seq Scan` even with the index, so it proves nothing.

## Exhausted pool (Hikari)

**Symptom:** `SQLTransientConnectionException: HikariPool-1 - Connection is not available, request timed out after 30000ms`, which Spring wraps in `CannotCreateTransactionException`; `hikaricp_connections_timeout_total` rising.

**How to inject:** holding connections outside the app does not exhaust Hikari; what exhausts it is the app holding them. Combine database latency with load above the pool, or a lock that blocks the app's transactions:
```yaml
faults:
  - type: command
    run: "psql postgresql://app:app@localhost:5432/app -c \"begin; lock table stock in access exclusive mode; select pg_sleep(60); commit;\" &"
    undo: "psql postgresql://app:app@localhost:5432/app -c \"select pg_terminate_backend(pid) from pg_stat_activity where query like '%pg_sleep(60)%' and pid <> pg_backend_pid()\""
load: {method: POST, path: /reservations, body: {productId: 42, qty: 1}, requests: 200, concurrency: 40}
```

**What breaks without protection:** `@Transactional` opens the connection at the start of the method; if the method also calls slow HTTP **inside** the transaction, the connection stays held for the duration of the external call. `spring.jpa.open-in-view=true` (default) holds the connection until the view renders.

**Correct pattern:** no remote I/O inside `@Transactional` (fetch shipping first, write later); `spring.jpa.open-in-view: false`; pool sized by the starting formula `connections ≈ database cores × 2`, divided by the number of app replicas; a bulkhead around the heavy routes **smaller** than the pool (`patterns.md` Bulkhead).

**Common mistake when applying it:** raising `maximum-pool-size` to 100 (Postgres degrades with too many connections and `max_connections` overflows with N replicas); a bulkhead of 50 with a pool of 10.

**How to verify:** with the lock active, requests fail in ≤ `connection-timeout` with 503, not 30 s; routes that do not touch `stock` stay at the baseline; coherent `max_p99_ms`.

## Deadlock / serialization failure

**Symptom:** `CannotAcquireLockException` (SQLState `40P01`, deadlock) or `40001` (serialization failure in `REPEATABLE READ`/`SERIALIZABLE`); Postgres log with `deadlock detected`; a sporadic error that disappears when repeated.

**How to inject:** two concurrent loads locking the same rows in reverse order (transfer A→B and B→A).
```yaml
faults:
  - type: command
    run: "for i in $(seq 200); do curl -s -o /dev/null -XPOST localhost:8080/transfers -H 'Content-Type: application/json' -d '{\"from\":\"B\",\"to\":\"A\",\"amount\":1}' & done"
load: {method: POST, path: /transfers, body: {from: A, to: B, amount: 1}, requests: 200, concurrency: 20}
```

**What breaks without protection:** the deadlock victim becomes a 500; if the client redoes it without idempotency, the transfer may be applied twice.

**Correct pattern:** (1) locking in a deterministic order (`select … where id in (:a, :b) order by id for update`) eliminates most cases; (2) retry of the **whole transaction** on `PessimisticLockingFailureException` (superclass of `CannotAcquireLockException`), with the retry annotation **outside** `@Transactional` and a short backoff with jitter (`java-spring.md` §7).

**Common mistake when applying it:** `@Retryable` and `@Transactional` on the same method without guaranteeing the proxy order (the retry runs inside the transaction already marked rollback-only); retry on the whole of `TransientDataAccessException` (it includes `QueryTimeoutException`, repeating a slow query).

**How to verify:** `max_error_rate` ≈ 0; sum invariant (`select sum(balance) from account` = initial total), because a badly handled deadlock + retry duplicates an entry.

## Primary failover

**Symptom:** errors for 10–60 s: `PSQLException: An I/O error occurred`, `Connection refused`, then `cannot execute INSERT in a read-only transaction` (SQLState `25006`) if old connections point to the demoted ex-primary.

**How to inject:** restart the database container during the load (approximates the failover cut), or `reset_peer` on all connections.
```yaml
faults:
  - type: docker
    action: restart
    container: postgres
    when: during
    delay_s: 5
```

**What breaks without protection:** Hikari discards broken connections by SQLState `08xxx`, but not by `25006`: connections to the demoted node stay in the pool until `max-lifetime` (30 min default).

**Correct pattern:** URL with multiple hosts and `targetServerType=primary` (`jdbc:postgresql://db1,db2/app?targetServerType=primary`) or a write endpoint that changes on failover (RDS/Patroni); `max-lifetime` shorter than the LB/proxy idle timeout and `keepalive-time` (e.g. 60 s); `exceptionOverrideClassName` to evict connections on `25006`; a short retry only on an idempotent operation; readiness with `db` to take the pod out of the load balancer while it has not reconnected (`java-spring.md` §8).

**Common mistake when applying it:** retrying a write without idempotency during the failover (the commit may have happened before the connection dropped); liveness with `db` (every pod restarts together).

**How to verify:** error window ≤ target (e.g. 30 s); after that, 0 errors; invariant "no duplicate write" (count by business key); pods did not restart (`docker inspect … RestartCount`).

## Dropped connection (network/idle)

**Symptom:** the first request after an idle period fails with `Connection reset`/`This connection has been closed`; a rare and random error.

**How to inject:** partial `reset_peer` on the Postgres proxy.
```yaml
faults:
  - type: toxic
    proxy: postgres
    toxic: reset_peer
    toxicity: 0.2
    attributes: {timeout: 100}
```

**What breaks without protection:** dead connections in the pool are handed to the app; each one becomes a 500.

**Correct pattern:** `max-lifetime` below any idle timeout along the path (firewall, PgBouncer, LB), `keepalive-time` active; Hikari validates with `isValid()` (JDBC4) when the connection has been idle, without `connection-test-query`.

**Common mistake when applying it:** `connection-test-query: select 1` on a JDBC4 driver (extra cost for no gain); a generic retry on `DataAccessException` hiding the problem.

**How to verify:** error < 1% with 20% of resets; no error on the first request after an idle `hold_s`.

## Replication lag

**Symptom:** the user creates something and does not see it on the next screen; "order not found" right after the 201; bugs that do not reproduce locally.

**How to inject:** pause the replica's replay.
```yaml
faults:
  - type: command
    run: "psql postgresql://app:app@localhost:5433/app -c 'select pg_wal_replay_pause()'"
    undo: "psql postgresql://app:app@localhost:5433/app -c 'select pg_wal_replay_resume()'"
```

**What breaks without protection:** reads routed to the replica (`AbstractRoutingDataSource` by `readOnly`) right after the write return 404/old state; worse: a business decision made on top of old data (checking the balance on the replica and debiting on the primary).

**Correct pattern:** read-your-writes: a read that decides a write goes to the primary (in the same write transaction); a read right after a write by the same user goes to the primary for a short window or until the replica reaches the write's LSN; the replica only for lag-tolerant reads (listings, reports).

**Common mistake when applying it:** `@Transactional(readOnly = true)` on a method that reads in order to decide and then calls another bean that writes; routing without `LazyConnectionDataSourceProxy` (the connection is chosen before `readOnly` is known).

**How to verify:** scenario with a POST followed by a GET of the same resource; invariant `http: GET …/orders/p-1` with `json_path: status` existing right after creation.

## Summary

| Failure | Injector | Pattern | Common mistake |
|---|---|---|---|
| Slow query | Chaos Monkey `repository` / toxic `latency` | `statement_timeout` + transaction timeout + `connection-timeout` | pool timeout only |
| Missing index | table with production volume | index in the order equality → range, `concurrently` | `@Index` on the entity only |
| Exhausted pool | lock through `psql` + load | no remote I/O in the transaction, `open-in-view: false`, pool + bulkhead | giant pool |
| Deadlock / serialization | load in reverse order | lock order + retry of the whole transaction | retry inside the transaction |
| Failover | `docker restart` with `when: during` | multi-host `targetServerType`, `max-lifetime`, readiness | liveness with db |
| Dropped connection | partial toxic `reset_peer` | `max-lifetime` < idle timeout, keepalive | unnecessary `connection-test-query` |
| Lagging replica | `pg_wal_replay_pause()` | read-your-writes, decision on the primary | `readOnly` in a flow that decides a write |
