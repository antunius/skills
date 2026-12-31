# Coordination between instances

A service with three replicas runs every `@Scheduled` method three times, and a lock with an expiration has two owners as soon as the work outlives it. Nothing fails when it happens: each instance is healthy and does its job, and what appears is the customer charged twice. The answer is rarely "add a lock". Make the instances take **different rows**, and make a repeated effect harmless.

## Which protection

Ask in this order and stop at the first that applies:

| Level | When | Protection | Template in `templates/patterns/scheduled-job/` |
|---|---|---|---|
| 1. **Claim per item** (default) | the work divides into rows: orders, invoices, e-mails | `for update skip locked` + lease + token per row, and a stable idempotency key per item. All instances work, on different rows | `ClaimedJobExample.java` |
| 2. **ShedLock** | the job is one block, and repeating it is safe or merely wasteful | one instance at a time, `lockAtMostFor` well above the longest measured run, database time | `ShedLockJobExample.java` |
| 3. **Lease with a fencing token** | one block, long, and two owners would do damage | a token that grows on every acquisition, checked in the same transaction as every write | `LeasedJobExample.java` |

What holds at every level:

- **A unique constraint on the effect comes first**, wherever the effect is a row (one ledger entry per invoice): it holds with any number of owners. The token is for what a constraint cannot express: a total, a status or a report that a late owner overwrites. A conditional transition (`update … where closed_at is null`) also refuses the late owner, when the first result is the one to keep.
- **Any lock with an expiration has one owner only until it expires.** A GC pause, a frozen container or a slow partner is enough for two.
- **The token protects writes in your database.** A remote call that has already left is not stopped, so the idempotency key at the destination is needed at all three levels.
- **Never hold a transaction open around the remote call** to keep a row locked: it holds a pool connection for as long as the partner takes. That is what the lease is for.
- `synchronized`, a flag in memory and `@Async` do not coordinate instances.
- Quartz with a clustered JDBC store, or a Kubernetes `CronJob` with `concurrencyPolicy: Forbid`, avoid the usual double run but not a crash midway: the key is still needed. If the project has one, keep it.
- A Redis lock is acceptable to save work (a cache stampede, `cache.md`), not to protect money.

## Scheduled job runs on every replica

**Symptom:** a charge, e-mail or report repeated as many times as there are replicas; it starts on the day the service is scaled, or only during a deploy, while the old and the new pod coexist; the logs of each pod, read alone, look right. The scan points it out as `RES-JOB-01`.

**How to inject:** two instances of the app (`./resilience/up.sh --two`) with work pending, and latency on the partner so that the runs overlap. Complete scenario: `templates/scenarios/scheduled-job-two-instances.yaml`.
```yaml
instances: 2
faults:
  - {type: toxic, proxy: shipping, toxic: latency, attributes: {latency: 300}}
  - type: command
    run: "docker exec chaos-postgres psql -U app -d app -c \"insert into invoice (id, amount) select 1000 + n, 10 from generate_series(1, 50) n\""
hold_s: 60
```
The job must run every few seconds. If the schedule comes from a property, override it in `docker-compose.app.yaml`. If it is fixed in the code (nightly, for example), do not change the code in `audit`: prove it with the test below and record the Docker scenario as not tested, with the reason.

**What breaks without protection:** both instances read the same `DUE` rows and both call the partner. Without a key, the customer pays twice. With a key, the money is right and the whole work is still done twice.

**Correct pattern:** level 1. If the job does not divide into rows, level 2 or 3.

**Common mistake when applying it:** a nightly job that nobody repeats when its owner dies or the partner fails (run it every few minutes over what is still missing); ShedLock with `lockAtMostFor` shorter than a slow run; no `lockAtLeastFor`, so a job that takes milliseconds runs again on the instance whose clock is late; a `status = 'PROCESSING'` column without a lease (the instance dies and the row stays there forever); `skip locked` in a transaction that ends before the work, without a lease or a mark (the lock is gone and the other instance takes the same rows); a new idempotency key on every attempt.

**How to verify:** the partner receives **exactly one call per row**, counted raw (the `wiremock` invariant counts repeated keys once and would hide the double work); no row left pending; at level 1, two different owners in the rows. **The run before the fix must be `REFUTED`**, in the same environment and schedule: if it holds, the two runs did not overlap and nothing was proven. Raise the latency or the number of rows. With ShedLock one instance is skipped by design, so that earlier run is the only evidence that both were trying.

Measured with a small Spring Boot 3.5 app, 50 invoices, two containers:

| Job | Calls to the partner | Verdict |
|---|---|---|
| no protection | 100 | `REFUTED` |
| level 1, claim per item | 50, by both instances | `HELD` |
| level 2, ShedLock 7.13 | 50 | `HELD` |
| level 3, lease with a token | 50 | `HELD` |

**Without Docker, or with a fixed schedule:** two application contexts on the same Postgres, calling the job directly.
```java
@Test
void twoInstancesChargeEachInvoiceOnce() {
    // partner: a stub on a free port that counts raw calls and takes 300 ms (WireMock with a fixed delay, for example)
    try (var a = start(); var b = start()) {                                  // two contexts = two instances
        // with fixedDelay, wait here for the first run, which happens on startup and finds nothing
        a.getBean(JdbcTemplate.class).update(
                "insert into invoice (id, amount) select n, 10 from generate_series(1, 10) n");
        var together = new CyclicBarrier(2);
        var runs = Stream.of(a, b).map(app -> CompletableFuture.runAsync(() -> {
            try { together.await(); } catch (Exception e) { throw new IllegalStateException(e); }
            app.getBean(BillingJob.class).chargeDue();
        })).toList();
        runs.forEach(CompletableFuture::join);
    }
    assertThat(rawCalls()).isEqualTo(10);                                     // before the fix: 20
}

private ConfigurableApplicationContext start() {                              // "-" turns off a cron that comes from a property
    return new SpringApplicationBuilder(App.class).run("--server.port=0", "--billing.cron=-",
            "--billing.interval-ms=3600000",                                  // fixedDelay: no second run during the test
            "--spring.datasource.url=" + db.getJdbcUrl(), "--partner.url=" + partnerUrl);     // db: PostgreSQLContainer
}
```
Measured with 10 invoices: 20 calls without protection, 20 with `synchronized`, 10 at each of the three levels. Two threads on the same bean are not enough: `synchronized` or a flag in memory would pass there and fail on two replicas. Even with two contexts, a `static` guard passes, because both share the JVM: look for one in the code.

## Lock expires with the work in progress

**Symptom:** rare and at bad moments (long GC, slow partner, a node with no CPU): a total or a status that goes back to an old value; two instances logging the same run; ShedLock's table showing a `locked_at` more recent than the start of a run that is still going.

**How to inject:** freeze the instance that owns the work for longer than the lease and wake it up after another one took over. Only for a job that **already has** a lock; without one, the proof is the scenario above. Complete scenario, with the owner's query for each level: `templates/scenarios/lease-expires-mid-job.yaml`.
```yaml
instances: 2
faults:
  - {type: toxic, proxy: shipping, toxic: latency, attributes: {latency: 5000}}      # the freeze lands during the call
  - type: command
    when: during
    run: "docker pause $(docker exec chaos-postgres psql -U app -d app -tAc \"select owner from job_lease where lease_until > now()\")"
    undo: "docker unpause chaos-app 2>/dev/null; docker unpause chaos-app-2 2>/dev/null; true"
hold_s: 50
```

**What breaks without protection:** the first owner wakes up, does not know that time has passed, and writes over what the second one wrote. Checking `if (stillOwner())` before writing only narrows the window: the pause can land between the check and the write.

**Correct pattern:** the check and the write in one transaction. Level 1: `update … where id = ? and claim_token = ?`. Level 3: renew the lease with `where token = ?` and write in the same transaction; no row updated means the lease was lost, and the job stops.

**Common mistake when applying it:** a token generated and never checked on the write; comparing `lease_until` with the application's clock instead of the database's `now()`; a lease for the whole batch instead of per item; renewing in a separate thread, which keeps the lease alive while the job is stuck; raising `lockAtMostFor` to hours, which exchanges two owners for a job that does not run until then when the instance dies.

**How to verify:** after the frozen instance wakes up and finishes, no result written by an owner that had lost the lease, nothing pending, and at most one effect per key at the partner (here repeated keys count once: the new owner may legitimately repeat the call). If nobody owned the work at that moment, or the lease did not expire during the freeze, `test.sh` answers `INCONCLUSIVE`: nothing was tested.

Measured with the same app, a 10 s lease and the owner frozen for about 45 s:

| Lock | What the first owner did when it woke up | Verdict |
|---|---|---|
| ShedLock, `lockAtMostFor` 10 s | overwrote the result, 32 s after the new owner had written it | `REFUTED` |
| level 3, lease with a token | write refused, result discarded | `HELD` |
| level 1, claim per item | write refused; the partner got the call twice, with the same key | `HELD` |
| level 1 with a 60 s lease | still the owner: nobody had taken over | `INCONCLUSIVE` |

The repeated call at level 1 is why the key is needed even when the token works.

## Summary

| Failure | Injector | Pattern | Common mistake |
|---|---|---|---|
| Job on every replica | two instances + latency on the partner | claim per item + stable key | a lock where rows would do; proving it without overlap |
| Lock expires midway | `docker pause` on the owner past the lease | token checked in the write's transaction | check before the write; longer lock instead of a token |
