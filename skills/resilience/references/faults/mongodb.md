# MongoDB failures

MongoDB accepts almost everything without complaining: a query with no index, an index that was only declared, a client with no time limit. The three appear together when the collection grows. The scan reads the code, the configuration and the `.js` migrations; it never connects to the database, so an index created by hand does not exist for it.

## Missing index

**Symptom:** a query that was fast at launch gets slower as the collection grows; `COLLSCAN` in the slow query log (`db.setProfilingLevel(0, { slowms: 100 })`), CPU and disk reads of the primary rising with the same traffic, then `MongoTimeoutException` (no free connection in the pool) on routes that do not use that collection. The scan points it out as `RES-MONGO-01`.

**How to inject:** data volume, not latency. Fill the collection with a production-like number of documents and distribution (`insertMany` in batches from `mongosh`) and run the same load.

**What breaks without protection:** each call reads the whole collection and takes a connection of the pool (100 by default) while it does; an `updateMulti` or a `deleteBy…` reads it all too. Reading that much pushes the useful data out of the cache, and the fast queries get slow with it.

**Correct pattern:** an index that starts with the fields compared by equality, then the sort, then the range: `find({ customerId, createdAt: { $gte } })` → `{ customerId: 1, createdAt: -1 }`. Each side of an `$or` needs its own. A rare value in a field with few values → a partial index (`partialFilterExpression: { status: "DUE" }`), with the same condition in the query. Use the stored name (`@Field`) and the whole path (`address.city`). Create it in a versioned migration:
```javascript
db.orders.createIndex({ customerId: 1, createdAt: -1 });
```

**Common mistake when applying it:** `{ status: 1, email: 1 }` for a filter by `email` (the index has to start with a field of the filter); an index for a pattern without an anchor or with `IgnoreCase` (a regular expression with `i` does not use the index well: store a normalized field, or use a collation in the index and in the query); a text index for an equality filter; one index per field instead of one for the query; an index for every finding (each one makes writes slower, and a small collection does not need it).

**How to verify:** `db.orders.find({…}).explain("executionStats")` on the collection with volume: `COLLSCAN` with `totalDocsExamined` much higher than `nReturned` before, `IXSCAN` with the two close after; same load, before/after p99.

Not verified by the scan: when nothing in the repository creates an index, they are probably managed outside, and the filters go to a warning instead of a finding; so do the ones that may be served by an index whose collection or fields the scan cannot read (a loop, `db.runCommand({ createIndexes: … })`, `ops::ensureIndex`). Not read: `@Aggregation`, the `Filters` of the driver, Querydsl, a `BulkOperations` kept in a variable, the condition of a partial index, indexes created by Liquibase or by a shell script that is not `.js`.

## Index that nobody creates

**Symptom:** the class has `@Indexed` or `@CompoundIndex`, and `db.orders.getIndexes()` shows only `_id_`. The query is slow, repeated values appear in a field with `unique = true`, or documents with `expireAfter` are never deleted. The scan points it out as `RES-MONGO-02`.

**How to inject:** nothing to inject: start the service on an empty database (Testcontainers) and list the indexes.

**What breaks without protection:** since Spring Data MongoDB 3.0 the annotations create nothing unless `auto-index-creation` is on. With `unique`, the insert that should have failed passes, and the service that relied on it to block a duplicate does the work twice.

**Correct pattern:** create it explicitly, in a migration (Mongock, `.js` script) or at startup with `mongoTemplate.indexOps(Order.class)`; the annotation remains as documentation. For a small service, `spring.data.mongodb.auto-index-creation: true` is enough; the name is the same in Spring Boot 3 and 4, although in Boot 4 the address moved to `spring.mongodb.uri`.

**Common mistake when applying it:** turning `auto-index-creation` on with a large collection already in production (the index is built during the deploy); creating a `unique` index without removing the duplicates first (it fails, and so does the startup); turning it on only in the development profile; `@Indexed` in a class without `@Document`, which Spring ignores unless it is inside a document.

**How to verify:** `db.orders.getIndexes()` in each environment; an integration test that inserts the same value twice and expects `DuplicateKeyException`.

## No operation timeout

**Symptom:** threads stuck in `SocketInputStream.read` below `com.mongodb`; the endpoint does not answer and does not fail; it only recovers when the server closes the connection. The scan points it out as `RES-MONGO-03`.

**How to inject:** Toxiproxy between the service and MongoDB, with the `timeout` toxic (the connection stays open and nothing comes back) and, separately, `latency`. With a replica set, use `directConnection=true` in the test URI, or the driver finds the real addresses and goes around the proxy.
```yaml
faults:
  - type: toxic
    proxy: mongo
    toxic: timeout
    attributes: {timeout: 0}
```

**What breaks without protection:** `socketTimeoutMS` is 0 by default, which means no limit, and `timeoutMS` is not set. `connectTimeoutMS` (10 s) and `serverSelectionTimeoutMS` (30 s) cover only the start: a query already sent waits for as long as the server takes. Each one holds a thread and a connection, until nothing is left for the other routes.

**Correct pattern:** a limit for the whole operation, above the slowest legitimate query:
```yaml
spring:
  data:
    mongodb:            # spring.mongodb.uri in Spring Boot 4
      uri: mongodb://db1,db2/app?replicaSet=rs0&timeoutMS=2000&serverSelectionTimeoutMS=2000
```
`timeoutMS` needs driver 5.2 or newer (it is still marked as alpha there); with an older one, `socketTimeoutMS=2000`. In code, `MongoClientSettingsBuilderCustomizer` with `timeout(2, SECONDS)`, or `applyToSocketSettings(s -> s.readTimeout(2, SECONDS))`. A slow query of its own gets `maxTimeMS` (`@Meta(maxExecutionTimeMs = …)`), so the server stops it too.

**Common mistake when applying it:** only `connectTimeoutMS`; `timeoutMS=0`, which means no limit and makes the driver ignore `socketTimeoutMS`; `timeoutMS` with an old driver, which does not know the option and goes on without a limit; a limit below a legitimate report or batch, which needs a client of its own; retrying a write that timed out without idempotency (it may have been applied).

**How to verify:** with the `timeout` toxic active, the call fails in about the configured time, not later; routes that do not use MongoDB stay at the baseline.

The scan looks at the address of every profile, except the ones of a developer's machine (`dev`, `local`, `test`, `docker`, `compose`). When one has a timeout and another does not, or one is hidden (`${MONGO_URI}`), it warns and names the files instead of pointing it out: check the value in each environment.

## Summary

| Failure | Injector | Pattern | Common mistake |
|---|---|---|---|
| Missing index | collection with production volume | index in the order equality → sort → range | index that does not start with the filter |
| Index that nobody creates | service on an empty database | migration, or `indexOps` at startup | trusting `@Indexed` |
| No operation timeout | toxic `timeout` | `timeoutMS` (or `socketTimeoutMS`) | `connectTimeoutMS` only |

Sources: Spring Data MongoDB ([index creation](https://docs.spring.io/spring-data/mongodb/reference/mongodb/mapping/mapping-index-management.html), [query methods](https://docs.spring.io/spring-data/mongodb/reference/mongodb/repositories/query-methods.html), [index creator](https://github.com/spring-projects/spring-data-mongodb/blob/main/spring-data-mongodb/src/main/java/org/springframework/data/mongodb/core/index/MongoPersistentEntityIndexCreator.java)); Spring Boot ([3.5 properties](https://github.com/spring-projects/spring-boot/blob/v3.5.0/spring-boot-project/spring-boot-autoconfigure/src/main/java/org/springframework/boot/autoconfigure/mongo/MongoProperties.java), [4.0 migration guide](https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-4.0-Migration-Guide)); MongoDB ([operation timeout](https://www.mongodb.com/docs/drivers/java/sync/current/connection/specify-connection-options/csot/), [socket settings](https://github.com/mongodb/mongo-java-driver/blob/main/driver-core/src/main/com/mongodb/connection/SocketSettings.java), [regular expressions and indexes](https://www.mongodb.com/docs/manual/reference/operator/query/regex/)).
