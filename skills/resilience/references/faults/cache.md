# Cache failures (Redis + Lettuce + Spring Cache)

A cache exists to make the system faster, not to keep it standing. If the service goes down when Redis goes down, the cache became a critical dependency without anyone deciding so. The failures below test both directions: the cache disappears (can the origin take it?) and the cache lies (old data, everyone going to the origin at the same time). Redis behind Toxiproxy works directly (`spring.data.redis.port` pointing to the proxy in the `chaos` profile).

## Redis down or slow

**Symptom:** with Redis down, 500 on routes with `@Cacheable` (`RedisConnectionFailureException`); with Redis hanging, requests slow by exactly `spring.data.redis.timeout` (60 s if not configured) and stuck threads.

**How to inject:** `proxy-down` (refused) and, separately, the `timeout` toxic (hanging), which is the worse case.
```yaml
faults:
  - type: toxic
    proxy: redis
    toxic: timeout
    attributes: {timeout: 0}
load: {method: GET, path: /products/42, requests: 300, concurrency: 30}
assertions: {max_error_rate: 0.01, max_p99_ms: 600}
```

**What breaks without protection:** `@Cacheable` propagates the cache's exception (the default `SimpleCacheErrorHandler` rethrows): the product exists in the database and the route gives 500. Lettuce, by default, **queues commands while disconnected** (`DisconnectedBehavior.DEFAULT` with auto-reconnect), so each call waits for the whole timeout.

**Correct pattern:** cache-aside with fallback to the origin:
- A `CacheErrorHandler` that logs/counts and goes on to the origin (implement `CachingConfigurer.errorHandler()`); in manual code, `try/catch` around `get`/`put`.
- short timeout on the cache (`spring.data.redis.timeout: 100–200ms`, `connect-timeout: 500ms`, `java-spring.md` §2): a slow cache must be treated as a miss.
- `ClientOptions.disconnectedBehavior(REJECT_COMMANDS)` through `LettuceClientConfigurationBuilderCustomizer`, to fail right away while disconnected.
- optional: circuit breaker on cache access so as not to pay the timeout on every call during the outage.

**Common mistake when applying it:** falling back to the origin without checking whether the origin can take 100% of the traffic (the cache had a 95% hit rate: the origin receives 20× the load, see "Stampede"); cache timeout equal to the origin's; using Redis as the **source of truth** (session, cart, lock, rate limit) without handling that case separately: there the failure is not a "miss", it is loss of state.

**How to verify:** error < 1% with Redis down; p99 ≤ origin + cache timeout (not 60 s); the database's `hikaricp_connections_active` during the failure fits in the pool (if it does not, see the next item).

## Stampede (mass cache miss)

**Symptom:** after a popular key expires, after a deploy that clears the cache or after Redis comes back empty, the origin gets a spike of identical calls; database CPU at 100% for seconds; latency in waves.

**How to inject:** slow origin (here a price service in WireMock; for a database origin, Chaos Monkey with `watchers: {repository: true}`) + reset journal + cache flush; measure how many times the origin was called.
```yaml
faults:
  - type: wiremock
    url: http://localhost:8089
    mapping:
      request: {method: GET, urlPath: /prices/42}
      response: {status: 200, fixedDelayMilliseconds: 800, jsonBody: {price: 10.0}}
  - type: command
    run: "curl -s -XDELETE localhost:8089/__admin/requests && docker exec redis redis-cli FLUSHALL"
load: {method: GET, path: /products/42, requests: 500, concurrency: 100}
invariants:
  - name: origin called few times for the same key
    command: "curl -s -XPOST localhost:8089/__admin/requests/count -d '{\"method\":\"GET\",\"urlPath\":\"/prices/42\"}' | sed 's/[^0-9]//g'"
    expect_max: 5
```

**What breaks without protection:** 100 concurrent requests miss together and all 100 go to the origin to compute the same value.

**Correct pattern:** request coalescing: one fetch per key, the rest wait for the result.
- Per instance: `@Cacheable(sync = true)` (only works with a single cache in the annotation and serializes per key within the JVM). With N replicas, there are still N calls, which is usually enough.
- Across instances: a short lock in Redis (`SET key:lock <id> NX PX 2000`), whoever did not get it waits and rereads, or serves stale.
- Early renewal (refresh-ahead/probabilistic) for hot keys, so that they never expire under load.

**Common mistake when applying it:** distributed lock without expiration (the instance dies and locks the key); `sync = true` believing it coordinates across replicas; forgetting that Redis itself coming back empty is a stampede on every key.

**How to verify:** count of calls to the origin ≤ replicas × keys; p99 without a spike after the flush.

## Stale data

**Symptom:** the customer updates their details and keeps seeing the old ones; a new price does not show up for minutes; divergence between instances.

**How to inject:** update the origin from outside (without going through the app) and read right after; or an invalidation × read race: concurrent write and read with a slow origin.
```yaml
faults:
  - type: command
    run: "psql postgresql://app:app@localhost:5432/app -c \"update product set price = 99.90 where id = 42\""
load: {method: GET, path: /products/42, requests: 50, concurrency: 5}
invariants:
  - name: new price visible after the TTL
    command: "sleep 6; curl -s localhost:8080/products/42 | sed -E 's/.*\"price\":([0-9.]+).*/\\1/'"
    expect: 99.9
```

**What breaks without protection:** without a TTL, the old data lives forever; with invalidation done **before** the commit, a concurrent read repopulates the cache with the old value still visible in the database.

**Correct pattern:** always a TTL (safety net), even with active invalidation; invalidate (`@CacheEvict` or `delete`) **after the commit** (`@TransactionalEventListener(phase = AFTER_COMMIT)` or `TransactionAwareCacheManagerProxy`/`RedisCacheManager.builder().transactionAware()`); for data that changes outside the app, invalidation by event (CDC) or a short TTL. Critical data (balance, stock for a decision) does not come from the cache: read it from the origin.

**Common mistake when applying it:** `@CachePut` with the object before the commit; making a business decision (is there stock?) with a cached value; long TTL "because it rarely changes".

**How to verify:** invariant above (new value visible in ≤ TTL); write × read concurrency test with no old value persisting after the TTL.

## Synchronized TTL (mass expiration)

**Symptom:** periodic spikes at the origin every exact N minutes after a warm-up or deploy.

**How to inject:** warm the cache with load, wait for the TTL and repeat the load (two scenarios in a row, or `hold_s` equal to the TTL between them), measuring the origin.

**What breaks without protection:** keys written together expire together: a scheduled stampede.

**Correct pattern:** TTL with jitter (e.g. 10 min ± 10%). Spring Data Redis 3.2+: `RedisCacheConfiguration.defaultCacheConfig().entryTtl((key, value) -> base.plusMillis(random(0, jitterMs)))` (`TtlFunction`); in older versions, `RedisTemplate` with a TTL computed per key.

**Common mistake when applying it:** jitter too small (1 s in 10 min spreads nothing); jitter only in the warm-up.

**How to verify:** calls to the origin per second without a spike after the TTL.

## Hot key

**Symptom:** a single Redis Cluster node with high CPU and latency, while the others are idle; `SLOWLOG` and `redis-cli --hotkeys` point to one key (product on sale, global config).

**How to inject:** high load concentrated on one key + latency on the Redis proxy to simulate the saturated node.
```yaml
faults:
  - type: toxic
    proxy: redis
    toxic: latency
    attributes: {latency: 150, jitter: 50}
load: {method: GET, path: /products/42, requests: 2000, concurrency: 200}
```

**What breaks without protection:** every request pays the hot node's latency; with a short cache timeout, it becomes a mass miss and falls on the origin.

**Correct pattern:** local cache (L1, Caffeine) with a short TTL (1–5 s) in front of Redis for hot keys; replicate the key with a suffix (`product:42:{0..N}`) and read from a random one; Lettuce with `ReadFrom.REPLICA_PREFERRED` for reads in a cluster with replicas.

**Common mistake when applying it:** L1 with a long TTL on data that needs consistency (each instance sees a different value); invalidating only Redis and forgetting the L1.

**How to verify:** route p99 with the latency active ≈ baseline (L1 absorbing it); commands per second on Redis drop.

## Summary

| Failure | Injector | Pattern | Common mistake |
|---|---|---|---|
| Redis down/slow | `proxy-down`, toxic `timeout` | `CacheErrorHandler` + short timeout + `REJECT_COMMANDS` | origin cannot take 100% of the load |
| Stampede | flush + slow origin | `@Cacheable(sync = true)`, short lock, refresh-ahead | lock without expiration |
| Stale data | update from outside, write × read race | always a TTL + evict after commit | business decision with cached data |
| Synchronized TTL | warm-up + wait for the TTL | TTL with jitter (`TtlFunction`) | insignificant jitter |
| Hot key | load on one key + latency | L1 Caffeine, replicated key, read from replica | long L1 without invalidation |
