# Network and infrastructure failures

Failures that do not belong to a specific dependency, but to the ground the service runs on: partitioned network, DNS, certificates, configuration and clock. They are rare, short-lived or happen once a year (certificate), and so nobody tests them. When they happen, they take everything down at the same time. Most are injected with `command` (Docker network, files, environment variables) or with Toxiproxy on several proxies at once.

## Network partition

**Symptom:** some of the instances see a dependency and some do not; errors on a single replica only; hanging connections (dropped packets produce no RST, so the client waits for the whole timeout); in Kafka, a consumer expelled from the group; with a distributed lock, two owners.

**How to inject:** disconnect one of two instances from the compose network (packets vanish, no RST). HTTP load does not reach `chaos-app-2` (the `app` proxy points only to the first instance), so what shows the partition is work that both do by themselves: a scheduled job or a consumer.
```yaml
instances: 2
faults:
  - {type: toxic, proxy: shipping, toxic: latency, attributes: {latency: 300}}      # the cut lands with work in progress
  - type: command                                  # ADJUST: 50 rows due, as in scheduled-job-two-instances.yaml
    run: "docker exec chaos-postgres psql -U app -d app -c \"insert into invoice (id, amount) select 2000 + n, 10 from generate_series(1, 50) n\""
  - type: command                                  # cuts only once chaos-app-2 owns rows; if it never does, INCONCLUSIVE
    when: during
    delay_s: 0
    run: "o=$(docker inspect -f '{{.Config.Hostname}}' chaos-app-2); for i in $(seq 60); do n=$(docker exec chaos-postgres psql -U app -d app -tAc \"select count(*) from invoice where owner = '$o' and status = 'DUE' and lease_until > now()\"); if [ \"$n\" -gt 0 ]; then docker network disconnect resilience-isolated chaos-app-2; exit; fi; sleep 0.3; done; exit 1"
    undo: "docker network connect resilience-isolated chaos-app-2"
hold_s: 90                                         # > lease of the rows the isolated instance had claimed
invariants:
  - name: every invoice charged by whoever was left
    command: "docker exec chaos-postgres psql -U app -d app -tAc \"select count(*) from ledger_entry where invoice_id between 2001 and 2050\""
    expect: 50
```

**What breaks without protection:** without connect/read timeouts, threads stuck until TCP gives up (minutes, because of the kernel's retransmissions); the isolated replica stays "ready" because readiness tests nothing, and the load balancer sends traffic to it; a TTL lock in Redis without fencing lets the isolated instance keep believing it holds the lock.

**Correct pattern:** explicit timeouts on all I/O (`java-spring.md` §2) turn a partition into a fast error; readiness with the **essential** dependencies takes the isolated instance out of the load balancer (`instance-lifecycle.md`); idempotency and retry on the client so the request is redone on the other replica; operations that require exclusivity use the database (unique, conditional update, `for update`) or a fencing token, not only a lock with a TTL.

**Common mistake when applying it:** testing only with `proxy-down` (connection refused is the "friendly" partition, the client finds out right away); readiness checking the dependency with the application's same long timeout (the probe hangs too and the kubelet marks the failure late).

**How to verify:** with the partition, errors concentrated within the timeout's duration (not minutes); after the `undo`, the replica returns to readiness `UP` on its own; uniqueness invariants if a lock/effect was at stake.

## DNS failing

**Symptom:** a burst of `UnknownHostException`; or the opposite: after the dependency changes IP (failover, new pod, blue/green), the service keeps hitting the old IP for a long time.

**How to inject:** stopping the dependency's container makes Docker's internal DNS stop resolving the name (NXDOMAIN, unlike `proxy-down`, which refuses the connection). For a changing IP: recreate the container with another IP.
```yaml
faults:
  - type: docker
    action: stop
    container: shipping-api
load: {method: POST, path: /checkout, body: {orderId: p-1}, requests: 200, concurrency: 20}
```

**What breaks without protection:** the JVM caches positive resolution for `networkaddress.cache.ttl` (30 s by default without a security manager; infinite in old configurations with a security manager) and negative resolution for `networkaddress.cache.negative.ttl` (10 s); connection pools (Hikari, HTTP keep-alive, Lettuce) keep connections to the old IP until they close them.

**Correct pattern:** controlled and short DNS TTL (`-Dsun.net.inetaddr.ttl=30` or `networkaddress.cache.ttl` in `java.security`), coherent with the record's TTL; connections with a maximum lifetime (Hikari `max-lifetime`, `maxLifeTime`/evict idle in the HTTP pool) to reopen and re-resolve; `UnknownHostException` treated as a transient failure by the CB/retry (it is a `ResourceAccessException` in `RestClient`); same fallback as for a dependency that is down.

**Common mistake when applying it:** TTL 0 (each request queries DNS, which becomes a bottleneck and a point of failure); an HTTP pool without a lifetime limit, so the DNS TTL achieves nothing.

**How to verify:** during the failure, the CB opens and the fallback responds; when the dependency comes back with another IP, the service recovers in ≤ DNS TTL + maximum connection lifetime.

## TLS / expired certificate

**Symptom:** `SSLHandshakeException: PKIX path validation failed: … validity check failed` on 100% of the calls from an exact time onwards; or, on the server side, all clients failing at the same time.

**How to inject:** start the dependency (WireMock HTTPS) with an expired certificate generated locally, or one that is trusted but for another host.
```yaml
faults:
  - type: command
    run: "keytool -genkeypair -alias wm -keyalg RSA -keystore /tmp/expired.jks -storepass password123 -dname CN=localhost -startdate -2d -validity 1 && docker compose -f resilience/docker-compose.chaos.yaml run -d --name wiremock-tls -v /tmp/expired.jks:/ks.jks -p 8443:8443 wiremock --https-port 8443 --https-keystore /ks.jks --keystore-password password123"
    undo: "docker rm -f wiremock-tls"
```

**What breaks without protection:** everything, all at once, and with no possible degradation: it is not a transient failure, retry does not help.

**Correct pattern:** automatic renewal (cert-manager, ACME) and an expiration alert ahead of time (days, through the `observability` skill); Spring Boot 3.1+ SSL bundles (`spring.ssl.bundle.pem.<name>`) and, on 3.2+, `reload-on-update: true` to change the certificate without a restart; an explicit truststore per client instead of the JVM's global one; TLS errors classified as **not** retryable and with their own alarm.

**Common mistake when applying it:** turning verification off (`TrustAllStrategy`, `NoopHostnameVerifier`) "to unblock production" and forgetting it there; retry and CB treating TLS as transient (hides the cause as an "unstable dependency").

**How to verify:** with the expired certificate, the call fails fast with a classified error (specific log/metric), without retry; a test that verification is still active (an invalid certificate **must** fail).

## Missing config or secret

**Symptom:** the app starts "healthy" and fails on the first request that uses the config (`NullPointerException`, `null` URL, 401 because of an empty password); or it starts with a development default in production.

**How to inject:** recreate the app without the environment variable.
```yaml
faults:
  - type: command
    run: "docker compose -f resilience/docker-compose.chaos.yaml stop app && docker compose -f resilience/docker-compose.chaos.yaml run -d --name app-no-config -e SHIPPING_API_KEY= -p 8080:8080 app"
    undo: "docker rm -f app-no-config && docker compose -f resilience/docker-compose.chaos.yaml start app"
hold_s: 30
```

**What breaks without protection:** `@Value("${shipping.api-key:}")` with an empty default; config read only at the moment of use; readiness stays `UP` and receives traffic.

**Correct pattern:** fail-fast at startup: `@ConfigurationProperties` + `@Validated` with `@NotBlank`/`@NotNull` (the app does not start, the deploy stops and the previous version keeps serving); no default for secrets; a secret manager with an explicit failure at boot.

**Common mistake when applying it:** a "safe" default that masks the absence (`localhost`, `changeme`); validating config in the `@PostConstruct` of a `@Lazy` bean (it only runs on the first call).

**How to verify:** without the variable, the container ends at startup with a clear message (`Binding to target … failed`), and the rolling deploy does not advance; with the variable, it starts normally.

## Clock skew

**Symptom:** JWT rejected because of `exp`/`nbf` on a single replica; events ordered wrongly; TTL/lock expiring early or late; "the record was updated before it was created".

**How to inject:** shifted clock in a container with libfaketime (Docker shares the kernel clock with the host, so `date -s` does not work).
```yaml
faults:
  - type: command
    run: "docker compose -f resilience/docker-compose.chaos.yaml -f resilience/docker-compose.app.yaml --profile two stop app-2 && docker compose -f resilience/docker-compose.chaos.yaml -f resilience/docker-compose.app.yaml --profile two run -d --no-deps --name app-2-skew -e LD_PRELOAD=/usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1 -e FAKETIME=-5m app-2"
    undo: "docker rm -f app-2-skew && docker compose -f resilience/docker-compose.chaos.yaml -f resilience/docker-compose.app.yaml --profile two start app-2"
```
The image must have `libfaketime` installed; on Kubernetes, Chaos Mesh `TimeChaos` (`injectors.md` §8).

**What breaks without protection:** ordering and deduplication based on `Instant.now()` from different machines; token validation without tolerance; "last write wins" by timestamp.

**Correct pattern:** do not trust the clock for ordering: aggregate version/sequence or a database sequence (`business-rules.md` "Out-of-order events"); business timestamps generated in a single place (database, `now()` in the insert); explicit tolerance on tokens (Spring Security's `JwtTimestampValidator` uses 60 s by default, adjust it consciously); monitored NTP/chrony; inject a `Clock` into the services to test time-based rules.

**Common mistake when applying it:** raising the JWT tolerance to minutes and hiding the broken NTP; comparing timestamps from different producers to decide which is "newer".

**How to verify:** with the shifted replica, ordering invariant (correct final version) and valid tokens accepted on all replicas; skew alert firing.

## Summary

| Failure | Injector | Pattern | Common mistake |
|---|---|---|---|
| Partition | `docker network disconnect` | timeouts + readiness with essentials + exclusivity in the database/fencing | testing only with connection refused |
| DNS | `docker stop` of the dependency (NXDOMAIN), new IP | short and coherent DNS TTL + maximum connection lifetime | TTL 0; pool without a maximum lifetime |
| Expired TLS | WireMock HTTPS with an expired cert | automatic renewal, alert, SSL bundle with reload, TLS not retryable | turning verification off |
| Missing config | recreate the app without the variable | `@ConfigurationProperties` + `@Validated`, fail-fast | default that masks it |
| Clock skew | libfaketime / `TimeChaos` | version/sequence, single-source timestamp, injectable `Clock` | ordering by timestamps from different machines |
