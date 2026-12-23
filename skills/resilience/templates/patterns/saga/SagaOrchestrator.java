package com.example.app.saga; // ADJUST

import com.example.app.saga.SagaDefinition.Context; // ADJUST
import com.example.app.saga.SagaDefinition.Step;
import com.example.app.saga.SagaDefinition.PermanentRejection;
import com.example.app.saga.SagaDefinition.Type;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ThreadLocalRandom;
import java.util.function.Function;
import java.util.stream.Collectors;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Executes sagas from the state in the database (Postgres). Requires @EnableScheduling.
 *
 * - No remote call inside a transaction: writes STARTED, calls, writes COMPLETED.
 * - Crash at any point: the lease expires, another instance takes over and repeats the step with the SAME key.
 * - Two instances: "skip locked" + lease. Whoever lost the lease cannot write (the token is checked), but its
 *   remote call may still go out: that is why the steps must be idempotent at the destination.
 * - Failed for good after the point of no return, or the compensation does not go through: INTERVENTION, with an alert.
 *
 * One instance executes one saga at a time. For more throughput, start more instances or call runPending()
 * from more threads. A flow with dozens of steps, human waits or waits of days: use an engine (Temporal, Camunda).
 */
@Component
public class SagaOrchestrator {

    private static final Logger log = LoggerFactory.getLogger(SagaOrchestrator.class);

    // ADJUST: per step. With this backoff, 20 attempts cover about 45 min of partner downtime (8 would cover only 2 min).
    // Before the point of no return, the SagaDefinition's deadline may end the wait first.
    private static final int MAX_ATTEMPTS = 20;
    private static final Duration INITIAL_BACKOFF = Duration.ofSeconds(1);
    private static final Duration MAX_BACKOFF = Duration.ofMinutes(5);
    private static final Duration LEASE = Duration.ofSeconds(60);       // ADJUST: > total timeout of ONE step
    private static final int MAX_SAGAS_PER_CYCLE = 100;

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final Map<String, SagaDefinition> definitions;

    public SagaOrchestrator(JdbcTemplate jdbc, PlatformTransactionManager txManager, List<SagaDefinition> definitions) {
        this.jdbc = jdbc;
        this.tx = new TransactionTemplate(txManager);
        this.definitions = definitions.stream().collect(Collectors.toMap(SagaDefinition::type, Function.identity()));
    }

    /**
     * Opens the saga in the caller's transaction (order + saga, or inbox + saga: all or nothing).
     * Returns false if a saga already exists for this key: repeated request or event.
     */
    @Transactional(propagation = Propagation.MANDATORY)
    public boolean start(String type, String businessKey, String payloadJson) {
        SagaDefinition def = definition(type);
        return jdbc.update("""
                insert into saga (id, type, business_key, payload, deadline_at)
                values (?, ?, ?, ?::jsonb, now() + ? * interval '1 second')
                on conflict (type, business_key) do nothing
                """, UUID.randomUUID(), type, businessKey, payloadJson, def.deadline().toSeconds()) == 1;
    }

    /**
     * Requests the cancellation. It is only a request: the worker decides, between one step and the next. If the
     * point of no return has passed, the saga completes (and the cancellation becomes another process: return, refund).
     */
    @Transactional
    public boolean requestCancellation(String type, String businessKey) {
        return jdbc.update("""
                update saga set cancel_requested = true, next_run_at = now(), updated_at = now()
                 where type = ? and business_key = ? and status = 'RUNNING'
                """, type, businessKey) == 1;
    }

    /** Operations: after resolving the cause of an INTERVENTION, continues from where it stopped. */
    @Transactional
    public boolean resume(UUID sagaId) {
        return jdbc.update("""
                update saga set status = previous_status, previous_status = null, attempts = 0,
                       next_run_at = now(), updated_at = now()
                 where id = ? and status = 'INTERVENTION'
                """, sagaId) == 1;
    }

    @Scheduled(fixedDelayString = "${saga.worker.interval-ms:500}")
    public void runPending() {
        for (int i = 0; i < MAX_SAGAS_PER_CYCLE; i++) {
            Execution saga = tx.execute(s -> claimNext());
            if (saga == null) {
                return;
            }
            try {
                if (saga.compensating()) {
                    compensate(saga);
                } else {
                    advance(saga);
                }
            } catch (LeaseLost e) {
                log.warn("saga {} taken over by another instance; abandoning", saga.id());
            }
        }
    }

    // ------------------------------------------------------------------ execution

    private void advance(Execution saga) {
        SagaDefinition def = definition(saga.type());
        Map<String, SavedStep> savedSteps = loadSteps(saga.id());
        boolean pastNoReturn = def.steps().stream().anyMatch(p -> p.type() == Type.POINT_OF_NO_RETURN
                && savedSteps.containsKey(p.name()) && savedSteps.get(p.name()).completed());
        int attempt = saga.attempt();

        for (Step step : def.steps()) {
            SavedStep saved = savedSteps.get(step.name());
            if (saved != null && saved.completed()) {
                continue;
            }
            // with no point of no return in the flow, a started RETRIABLE step plays that role
            boolean canGiveUp = !pastNoReturn && step.type() != Type.RETRIABLE;
            if (canGiveUp) {
                String reason = reasonToGiveUp(saga.id());
                if (reason != null) {
                    startCompensation(saga, reason);
                    return;
                }
            }
            markStarted(saga, step.name());
            String result;
            try {
                checkLimit(attempt);
                result = step.execute(context(saga, step.name(), savedSteps));
            } catch (PermanentRejection e) {
                if (canGiveUp) {
                    startCompensation(saga, step.name() + ": " + e.getMessage());
                } else {
                    requestIntervention(saga, "RUNNING", step.name() + " refused after the point of no return: " + e.getMessage());
                }
                return;
            } catch (RuntimeException e) {
                // timeout, 5xx, connection: the step MAY have happened. Repeat with the same key.
                if (attempt < MAX_ATTEMPTS) {
                    reschedule(saga, attempt, step.name() + ": " + e);
                } else if (canGiveUp) {
                    startCompensation(saga, step.name() + " exhausted its attempts: " + e);
                } else {
                    requestIntervention(saga, "RUNNING", step.name() + " exhausted its attempts: " + e);
                }
                return;
            }
            markCompleted(saga, step.name(), result);
            savedSteps.put(step.name(), new SavedStep("COMPLETED", result));
            pastNoReturn |= step.type() == Type.POINT_OF_NO_RETURN;
            attempt = 1;
        }
        finish(saga, "COMPLETED");
    }

    /** Undoes, in reverse order, every started step — including the one nobody knows whether it happened. */
    private void compensate(Execution saga) {
        SagaDefinition def = definition(saga.type());
        Map<String, SavedStep> savedSteps = loadSteps(saga.id());
        int attempt = saga.attempt();

        for (int i = def.steps().size() - 1; i >= 0; i--) {
            Step step = def.steps().get(i);
            SavedStep saved = savedSteps.get(step.name());
            if (saved == null || "COMPENSATED".equals(saved.status())) {
                continue;
            }
            renewLease(saga);
            try {
                checkLimit(attempt);
                step.compensate(context(saga, step.name(), savedSteps));
            } catch (RuntimeException e) {
                if (attempt < MAX_ATTEMPTS) {
                    reschedule(saga, attempt, "compensate " + step.name() + ": " + e);
                } else {
                    requestIntervention(saga, "COMPENSATING", "compensation of " + step.name() + " does not go through: " + e);
                }
                return;
            }
            withLease(saga, "attempts = 0", () -> jdbc.update(
                    "update saga_step set status = 'COMPENSATED', updated_at = now() where saga_id = ? and step = ?",
                    saga.id(), step.name()));
            attempt = 1;
        }
        finish(saga, "COMPENSATED");
    }

    /** The attempt is counted when the saga is claimed: a step that takes down the JVM also exhausts the limit. */
    private static void checkLimit(int attempt) {
        if (attempt > MAX_ATTEMPTS) {
            throw new IllegalStateException("previous attempts did not finish (crash?)");
        }
    }

    // ------------------------------------------------------------------ state

    private Execution claimNext() {
        UUID token = UUID.randomUUID();
        // only types this version knows: in a gradual deploy, the old instance does not pick up a new saga
        String types = definitions.keySet().stream().map(t -> "?").collect(Collectors.joining(","));
        var args = new ArrayList<Object>(List.of(token, LEASE.toSeconds()));
        args.addAll(definitions.keySet());
        return jdbc.query("""
                update saga set lease_token = ?, lease_until = now() + ? * interval '1 second',
                       attempts = attempts + 1
                 where id = (select id from saga
                              where status in ('RUNNING', 'COMPENSATING')
                                and next_run_at <= now()
                                and (lease_until is null or lease_until < now())
                                and type in (%s)
                              order by next_run_at
                              limit 1
                                for update skip locked)
                returning id, type, business_key, payload::text as payload, status, attempts
                """.formatted(types),
                (rs, n) -> new Execution(rs.getObject("id", UUID.class), rs.getString("type"),
                        rs.getString("business_key"), rs.getString("payload"),
                        "COMPENSATING".equals(rs.getString("status")), rs.getInt("attempts"), token),
                args.toArray()).stream().findFirst().orElse(null);
    }

    private void markStarted(Execution saga, String step) {
        withLease(saga, null, () -> jdbc.update("""
                insert into saga_step (saga_id, step, status) values (?, ?, 'STARTED')
                on conflict (saga_id, step) do nothing
                """, saga.id(), step));
    }

    private void markCompleted(Execution saga, String step, String result) {
        withLease(saga, "attempts = 0, last_error = null", () -> jdbc.update("""
                update saga_step set status = 'COMPLETED', result = ?, updated_at = now()
                 where saga_id = ? and step = ?
                """, result, saga.id(), step));
    }

    private void renewLease(Execution saga) {
        withLease(saga, null, () -> { });
    }

    /** Writes the progress and renews the lease in the same transaction, only if this instance still owns it. */
    private void withLease(Execution saga, String extra, Runnable write) {
        tx.executeWithoutResult(s -> {
            int rows = jdbc.update("update saga set lease_until = now() + ? * interval '1 second', updated_at = now()"
                    + (extra == null ? "" : ", " + extra) + " where id = ? and lease_token = ?",
                    LEASE.toSeconds(), saga.id(), saga.token());
            if (rows == 0) {
                throw new LeaseLost();
            }
            write.run();
        });
    }

    private void startCompensation(Execution saga, String reason) {
        log.warn("saga {} ({} {}) will compensate: {}", saga.id(), saga.type(), saga.businessKey(), reason);
        release(saga, "status = 'COMPENSATING', attempts = 0, next_run_at = now(), last_error = ?", truncate(reason));
    }

    private void reschedule(Execution saga, int attempt, String error) {
        long ceiling = Math.min(MAX_BACKOFF.toMillis(), INITIAL_BACKOFF.toMillis() << Math.min(attempt - 1, 20));
        long delay = ceiling / 2 + ThreadLocalRandom.current().nextLong(ceiling / 2 + 1);  // jitter
        log.info("saga {} attempt {} failed, retrying in {} ms: {}", saga.id(), attempt, delay, error);
        release(saga, "attempts = ?, next_run_at = now() + ? * interval '1 millisecond', last_error = ?",
                attempt, delay, truncate(error));
    }

    private void requestIntervention(Execution saga, String previousStatus, String reason) {
        log.error("saga {} ({} {}) needs INTERVENTION: {}", saga.id(), saga.type(), saga.businessKey(), reason);
        release(saga, "status = 'INTERVENTION', previous_status = ?, last_error = ?", previousStatus, truncate(reason));
    }

    private void finish(Execution saga, String status) {
        release(saga, "status = ?", status);
    }

    private void release(Execution saga, String set, Object... values) {
        var args = new ArrayList<Object>(List.of(values));
        args.add(saga.id());
        args.add(saga.token());
        int rows = jdbc.update("update saga set " + set + ", lease_token = null, lease_until = null, updated_at = now()"
                + " where id = ? and lease_token = ?", args.toArray());
        if (rows == 0) {
            throw new LeaseLost();
        }
    }

    private String reasonToGiveUp(UUID sagaId) {
        return jdbc.queryForObject("""
                select case when cancel_requested then 'cancellation requested'
                            when deadline_at < now() then 'saga deadline expired' end
                  from saga where id = ?
                """, String.class, sagaId);
    }

    private Map<String, SavedStep> loadSteps(UUID sagaId) {
        var steps = new HashMap<String, SavedStep>();
        jdbc.query("select step, status, result from saga_step where saga_id = ?", rs -> {
            steps.put(rs.getString("step"), new SavedStep(rs.getString("status"), rs.getString("result")));
        }, sagaId);
        return steps;
    }

    private static Context context(Execution saga, String step, Map<String, SavedStep> savedSteps) {
        var results = new HashMap<String, String>();
        savedSteps.forEach((name, p) -> results.put(name, p.result()));
        return new Context(saga.id(), saga.businessKey(), saga.payload(), step, results);
    }

    private SagaDefinition definition(String type) {
        SagaDefinition def = definitions.get(type);
        if (def == null) {
            throw new IllegalArgumentException("saga without a definition: " + type);
        }
        return def;
    }

    private static String truncate(String s) {
        return s.length() <= 1000 ? s : s.substring(0, 1000);
    }

    private record Execution(UUID id, String type, String businessKey, String payload, boolean compensating,
                            int attempt, UUID token) {}

    private record SavedStep(String status, String result) {
        boolean completed() {
            return "COMPLETED".equals(status);
        }
    }

    private static class LeaseLost extends RuntimeException {}
}
