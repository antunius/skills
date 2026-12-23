# Instance lifecycle failures

Instances die all the time for normal reasons: deploy, autoscaling, drained node, OOM, preemption. Each of these deaths happens with requests in flight, messages halfway through and open connections. A resilient service treats "I was shut down" as a common event: it finishes what it can, leaves the load balancer before stopping and leaves the rest safe to be redone. Base configuration in `java-spring.md` §8. The scenarios use `docker` with `when: during` to hit the load in the middle.

## Pod killed in the middle of a request (SIGKILL / crash)

**Symptom:** burst of `connection reset`/502 at the gateway at the time of the crash; operations the client sees as failed but that were partially applied; messages reprocessed after the restart.

**How to inject:**
```yaml
faults:
  - type: docker
    action: kill
    container: app
    signal: KILL
    when: during
    delay_s: 3
load: {method: POST, path: /orders, body: {customerId: c-1, cartId: car-5, amount: 100}, requests: 200, concurrency: 20, retries: 2, idempotency_key: same}
invariants:
  - name: one order per cart even with the crash and the retry
    sql: "select count(*) from orders where cart_id = 'car-5'"
    dsn: postgresql://app:app@localhost:5432/app
    expect: 1
```

**What breaks without protection:** a request killed after the commit and before the response: the client redoes and duplicates it; a multi-step flow stopped midway (intermediate state without an owner); in-memory work (`@Async`, internal queue, buffer) lost forever.

**Correct pattern:** SIGKILL cannot be handled, so the design must tolerate it: requests with an effect idempotent for the retry (`business-rules.md`); short transactions and one commit per step, with explicit state (`consistency.md`); statelessness: nothing that matters only in memory (internal queue → table/Kafka, session → external store); idempotent Kafka consumer (the uncommitted batch comes back).

**Common mistake when applying it:** `@Async` to "respond fast" with the work only in memory; local cache as the source of truth; idempotency that stores the key in memory.

**How to verify:** uniqueness invariant; no orphan intermediate state after a time T (`consistency.md`); after the `start`, consumer lag returns to 0 and the single-effect invariant holds.

## Deploy / rolling restart (SIGTERM)

**Symptom:** spike of 502/503 on each deploy; connections refused for 1–2 s; `Connection reset` on long requests; "we only deploy in the late afternoon because it causes errors".

**How to inject:** SIGTERM during the load; with compose running two replicas behind a proxy/LB, it simulates the rolling restart.
```yaml
faults:
  - type: docker
    action: signal
    signal: TERM
    container: app-1
    when: during
    delay_s: 3
load: {method: GET, path: /orders/p-1, requests: 1000, concurrency: 30}
assertions: {max_error_rate: 0.0}
```

**What breaks without protection:** without `server.shutdown=graceful`, Tomcat closes in-flight connections immediately; even with graceful, the load balancer keeps sending traffic for a few seconds after the SIGTERM (Kubernetes removes the endpoint in parallel, not beforehand).

**Correct pattern:** `server.shutdown: graceful` + `spring.lifecycle.timeout-per-shutdown-phase` ≥ p99 of the longest request; on SIGTERM Spring changes readiness to `REFUSING_TRAFFIC`; `preStop: sleep 5–10` for the endpoint to leave the Service before Tomcat stops accepting; `terminationGracePeriodSeconds` > `preStop` + `timeout-per-shutdown-phase`; deployment with `maxUnavailable: 0`, `maxSurge: 1`; `PodDisruptionBudget` so that a node drain does not take down all the replicas.

**Common mistake when applying it:** `terminationGracePeriodSeconds: 30` (default) with `timeout-per-shutdown-phase: 30s` + a `preStop` of 10 s (the kubelet sends SIGKILL in the middle of the drain); a Kafka consumer or long `@Scheduled` that does not respect the shutdown; forgetting the `preStop` believing that graceful solves it alone.

**How to verify:** `assertions.max_error_rate: 0` across the SIGTERM with two replicas; logs show "Commencing graceful shutdown" and "Graceful shutdown complete" before the process ends.

## Ignored SIGTERM

**Symptom:** every deploy takes exactly the grace period (10 s in Docker, 30 s in Kubernetes) and ends with exit code 137; graceful shutdown configured but never runs (no shutdown log).

**How to inject:** the same `signal: TERM` as above, watching the time until the container stops and the exit code (`docker inspect -f '{{.State.ExitCode}}' app-1`).

**What breaks without protection:** the JVM is not PID 1. `ENTRYPOINT java -jar app.jar` in **shell form** (or `sh -c "java …"`, an entry script without `exec`) makes `sh` PID 1, and it does not forward the SIGTERM: Spring never knows it is going to die and gets a SIGKILL.

**Correct pattern:** `ENTRYPOINT ["java", "-jar", "/app.jar"]` (exec form) or `exec java …` in the script; with child processes, `tini`/`docker run --init`. Images generated by `spring-boot:build-image` (Buildpacks) already handle this.

**Common mistake when applying it:** fixing the Dockerfile and keeping an entry script that does `java … &` and `wait`; an entry script with `exec java … | tee app.log` (the pipe keeps the shell as PID 1 and the signal does not reach the JVM).

**How to verify:** after the SIGTERM, the container ends in < grace period with exit code 143 (SIGTERM handled) and the graceful shutdown log appears.

## OOM

**Symptom:** the container restarts with exit code 137 and `OOMKilled: true` without `OutOfMemoryError` in the log (the kernel killed it before the JVM noticed); or `OutOfMemoryError: Java heap space` followed by erratic behavior (dead threads, consumer stopped but pod "healthy").

**How to inject:** low memory limit + load that allocates (report, upload, listing without pagination), or Chaos Monkey `memoryActive`.
```yaml
faults:
  - type: docker
    action: limit
    container: app
    memory: 384m
    restore_memory: 1g
load: {method: GET, path: /reports/sales?period=year, requests: 20, concurrency: 5, client_timeout_s: 30}
```

**What breaks without protection:** a fixed `-Xmx` larger than the container's limit, or a heap without an explicit limit added to metaspace/threads/direct buffers: the kernel kills the process; a listing without pagination loads the whole table.

**Correct pattern:** `-XX:MaxRAMPercentage=70–75` (leaves room for non-heap) instead of a fixed `-Xmx`; `-XX:+ExitOnOutOfMemoryError` for the JVM to exit cleanly instead of carrying on half alive (the orchestrator restarts it); pagination/streaming on large queries; upload and payload size limits; bulkhead on the heavy routes.

**Common mistake when applying it:** raising the memory limit without finding the leak; `-XX:+HeapDumpOnOutOfMemoryError` writing a heap-sized dump to ephemeral disk (a full disk is the next failure).

**How to verify:** with the limit, the heavy route fails with a controlled 503/413 and the rest of the service stays at the baseline; no exit 137.

## Slow startup

**Symptom:** pod in `CrashLoopBackOff` in a slower environment or under load: liveness kills the app before it finishes starting; or traffic arrives before the warm-up (first seconds with a high p99).

**How to inject:** limit CPU during the start (`docker update --cpus 0.3` before the `restart`).
```yaml
faults:
  - type: docker
    action: limit
    container: app
    cpus: "0.3"
    restore_cpus: "2"
  - type: docker
    action: restart
    container: app
```

**What breaks without protection:** a `livenessProbe` with `initialDelaySeconds` calibrated on the developer's machine; readiness true before caches, pools and consumers are ready.

**Correct pattern:** `startupProbe` (liveness and readiness only begin after it) with `failureThreshold × periodSeconds` ≥ worst measured start; readiness `UP` only after `ApplicationReadyEvent` (Spring default with probes enabled) and the necessary warm-ups; `minReadySeconds` in the deployment.

**Common mistake when applying it:** "solving" it by raising the liveness `initialDelaySeconds` to 5 min (it also delays detecting a real hang); heavy warm-up on the main thread without a time limit.

**How to verify:** with limited CPU, the app starts without a restart; the first request only arrives with readiness `UP`.

## Liveness ≠ readiness

**Symptom:** the database is down for 1 minute and **all** the pods restart in a loop; when the database comes back, no pod is ready and the service takes minutes to return.

**How to inject:** take down the dependency and watch the containers' `RestartCount`.
```yaml
faults:
  - type: proxy-down
    proxy: postgres
hold_s: 90
invariants:
  - name: app did not restart because of the database
    command: "docker inspect -f '{{.RestartCount}}' app"
    expect: 0
```

**What breaks without protection:** liveness including `db`/`redis`/`kafka` (the old habit of using `/actuator/health` as liveness includes everything).

**Correct pattern:** `management.endpoint.health.group.liveness.include: livenessState` and readiness with the essential dependencies (`java-spring.md` §8); liveness fails only when the app is unrecoverable (internal deadlock, `LivenessState.BROKEN` published by the app itself).

**Common mistake when applying it:** readiness including an **optional** dependency (a cache Redis outage takes every pod out of the load balancer); probe pointing to `/actuator/health` instead of `/actuator/health/liveness`.

**How to verify:** restart invariant = 0; readiness becomes `OUT_OF_SERVICE` during the failure and returns to `UP` on its own after `finally`.

## Summary

| Failure | Injector | Pattern | Common mistake |
|---|---|---|---|
| Kill in the middle of a request | `docker kill` with `when: during` | idempotency + explicit state + stateless | in-memory work only (`@Async`) |
| Deploy / rolling | `docker signal TERM` with `when: during` | graceful shutdown + `preStop` + coherent grace period + PDB | grace period shorter than the drain |
| Ignored SIGTERM | `signal TERM` + exit code | ENTRYPOINT exec form / `tini` | shell form, script without `exec` |
| OOM | `docker limit memory`, Chaos Monkey memory | `MaxRAMPercentage`, `ExitOnOutOfMemoryError`, pagination | `-Xmx` ≥ container limit |
| Slow startup | `docker limit cpus` + restart | `startupProbe`, readiness after warm-up | liveness with a huge delay |
| Liveness with a dependency | `proxy-down` + `hold_s` | liveness with internal state only; readiness with essentials | readiness with an optional dependency |
