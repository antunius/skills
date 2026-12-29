package com.example.app.job; // ADJUST

import java.math.BigDecimal;
import java.net.InetAddress;
import java.net.UnknownHostException;
import java.time.Duration;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.ThreadLocalRandom;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Level 1: every instance runs the job, and each one claims different rows (Postgres). Requires @EnableScheduling.
 *
 * - "for update skip locked": two instances never claim the same row at the same time. No lock around the job.
 * - The charge runs outside a transaction, with the SAME Idempotency-Key on every attempt and every instance: a lease may
 *   expire with the call on its way, and the token cannot call it back.
 * - The result is written only with the token of the claim: whoever lost the row writes nothing.
 * - The instance dies: the lease expires and another one repeats the row.
 *
 * Do NOT use when the work does not divide into rows (a report, a closing): see LeasedJobExample.
 */
@Component
public class ClaimedJobExample {

    private static final Logger log = LoggerFactory.getLogger(ClaimedJobExample.class);

    private static final int BATCH = 20;                                  // ADJUST
    private static final int MAX_ATTEMPTS = 10;                           // ADJUST: charges tried, outage you want to withstand
    private static final Duration INITIAL_BACKOFF = Duration.ofSeconds(5);
    private static final Duration MAX_BACKOFF = Duration.ofMinutes(10);

    /** The project's client. It needs its own connect and read timeouts, shorter than LEASE. */
    public interface PaymentGateway {
        String charge(String idempotencyKey, BigDecimal amount);
    }

    record Claim(long invoiceId, BigDecimal amount, UUID token) {}

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final PaymentGateway gateway;
    private final Duration lease;
    private final String owner = hostName();

    public ClaimedJobExample(JdbcTemplate jdbc, PlatformTransactionManager txManager, PaymentGateway gateway,
                             // ADJUST: > total timeout of ONE charge
                             @Value("${billing.lease:60s}") Duration lease) {
        this.jdbc = jdbc;
        this.tx = new TransactionTemplate(txManager);
        this.gateway = gateway;
        this.lease = lease;
    }

    @Scheduled(fixedDelayString = "${billing.interval-ms:5000}")
    public void chargeDue() {
        for (Claim c : claim(BATCH)) {
            Optional<Integer> started = startAttempt(c);
            if (started.isEmpty()) {               // the batch took longer than the lease: the row has another owner
                log.warn("invoice {} was claimed by another instance; skipping", c.invoiceId());
                continue;
            }
            int attempt = started.get();
            try {
                if (attempt > MAX_ATTEMPTS) {
                    throw new IllegalStateException("previous attempts did not finish (crash?)");
                }
                String chargeId = gateway.charge("invoice-" + c.invoiceId(), c.amount());   // stable Idempotency-Key
                if (!markCharged(c, chargeId)) {
                    log.warn("invoice {}: lease lost during the charge; the new owner records it", c.invoiceId());
                }
            } catch (RuntimeException e) {
                // a timeout does not say whether it charged: repeat with the same key
                reschedule(c, attempt, e);
            }
        }
    }

    /** One statement, one short transaction. */
    List<Claim> claim(int batch) {
        UUID token = UUID.randomUUID();
        return jdbc.query("""
                update invoice set owner = ?, claim_token = ?,
                       lease_until = now() + ? * interval '1 second'
                 where id in (select id from invoice
                               where status = 'DUE' and next_attempt_at <= now()
                                 and (lease_until is null or lease_until < now())
                               order by next_attempt_at
                               limit ?
                                 for update skip locked)
                returning id, amount
                """,
                (rs, n) -> new Claim(rs.getLong("id"), rs.getBigDecimal("amount"), token),
                owner, token, lease.toSeconds(), batch);
    }

    /**
     * Right before each charge: renews the lease, which covers one charge and not the whole batch, and counts the attempt.
     * Counted before the call, so that a row that takes down the JVM also runs out. Empty = the row has another owner.
     */
    Optional<Integer> startAttempt(Claim c) {
        return jdbc.query("""
                update invoice set lease_until = now() + ? * interval '1 second', attempts = attempts + 1
                 where id = ? and claim_token = ? and status = 'DUE'
                returning attempts
                """, (rs, n) -> rs.getInt("attempts"), lease.toSeconds(), c.invoiceId(), c.token()).stream().findFirst();
    }

    /** Status and ledger together, only if the row is still ours. */
    boolean markCharged(Claim c, String chargeId) {
        return Boolean.TRUE.equals(tx.execute(s -> {
            int rows = jdbc.update("""
                    update invoice set status = 'PAID', lease_until = null, last_error = null
                     where id = ? and claim_token = ? and status = 'DUE'
                    """, c.invoiceId(), c.token());
            if (rows == 0) {
                return false;
            }
            jdbc.update("insert into ledger_entry (invoice_id, amount, charge_id) values (?, ?, ?)",
                    c.invoiceId(), c.amount(), chargeId);
            return true;
        }));
    }

    /** Backoff with jitter; out of attempts, FAILED is visible and has an alert. */
    void reschedule(Claim c, int attempt, RuntimeException cause) {
        boolean exhausted = attempt >= MAX_ATTEMPTS;
        long ceiling = Math.min(MAX_BACKOFF.toMillis(), INITIAL_BACKOFF.toMillis() << Math.min(attempt - 1, 20));
        long delay = ceiling / 2 + ThreadLocalRandom.current().nextLong(ceiling / 2 + 1);
        jdbc.update("""
                update invoice set status = ?, lease_until = null, last_error = ?,
                       next_attempt_at = now() + ? * interval '1 millisecond'
                 where id = ? and claim_token = ? and status = 'DUE'
                """, exhausted ? "FAILED" : "DUE", String.valueOf(cause), delay, c.invoiceId(), c.token());
        log.warn("invoice {} attempt {} failed{}", c.invoiceId(), attempt, exhausted ? ", giving up" : "", cause);
    }

    static String hostName() {
        try {
            return InetAddress.getLocalHost().getHostName();
        } catch (UnknownHostException e) {
            return "unknown";
        }
    }
}
