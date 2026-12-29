package com.example.app.job; // ADJUST

import java.math.BigDecimal;
import java.time.Duration;
import java.time.LocalDate;
import java.util.Optional;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Level 3: one owner, and whoever lost the lease cannot write (Postgres). Requires @EnableScheduling.
 *
 * - The token grows on every acquisition. Each write renews the lease and checks the token in its own transaction: the
 *   update locks the lease row, so nobody acquires it between the check and the write.
 * - It protects what is written in THIS database. A remote call already on its way is not stopped: send a stable key.
 *
 * Do NOT use when the work divides into rows (ClaimedJobExample), nor when a unique constraint already prevents the
 * second effect.
 */
@Component
public class LeasedJobExample {

    private static final Logger log = LoggerFactory.getLogger(LeasedJobExample.class);
    private static final String JOB = "daily-closing";

    /** The project's client: a slow read, with timeouts of its own. */
    public interface Acquirer {
        BigDecimal settledTotal(LocalDate day);
    }

    record Lease(String name, long token) {}

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final Acquirer acquirer;
    private final Duration duration;
    private final String owner = ClaimedJobExample.hostName();

    public LeasedJobExample(JdbcTemplate jdbc, PlatformTransactionManager txManager, Acquirer acquirer,
                            // ADJUST: > longest stretch between two writes
                            @Value("${closing.lease:60s}") Duration duration) {
        this.jdbc = jdbc;
        this.tx = new TransactionTemplate(txManager);
        this.acquirer = acquirer;
        this.duration = duration;
    }

    @Scheduled(cron = "${closing.cron:0 0 3 * * *}")
    public void closeYesterday() {
        LocalDate day = jdbc.queryForObject("select current_date - 1", LocalDate.class);
        Optional<Lease> acquired = acquire(JOB);
        if (acquired.isEmpty()) {
            return;                                               // another instance is on it
        }
        Lease lease = acquired.get();
        try {
            if (closed(day)) {
                return;                                           // the other instance finished before we acquired it
            }
            BigDecimal total = acquirer.settledTotal(day);        // slow, outside a transaction
            if (!writeIfOwner(lease, () -> save(day, total, lease))) {
                log.warn("closing of {}: lease {} lost, result discarded", day, lease.token());
            }
        } finally {
            release(lease);
        }
    }

    /** Empty = it has an owner. The token comes from the database, so it never repeats nor goes back. */
    Optional<Lease> acquire(String name) {
        return jdbc.query("""
                insert into job_lease (name, owner, token, lease_until)
                values (?, ?, 1, now() + ? * interval '1 second')
                on conflict (name) do update
                   set owner = excluded.owner, token = job_lease.token + 1, lease_until = excluded.lease_until
                 where job_lease.lease_until < now()
                returning token
                """, (rs, n) -> new Lease(name, rs.getLong("token")), name, owner, duration.toSeconds())
                .stream().findFirst();
    }

    /** False = the lease was lost and nothing was written. Long jobs: call it at every partial write. */
    boolean writeIfOwner(Lease lease, Runnable write) {
        return Boolean.TRUE.equals(tx.execute(s -> {
            int rows = jdbc.update("""
                    update job_lease set lease_until = now() + ? * interval '1 second'
                     where name = ? and token = ?
                    """, duration.toSeconds(), lease.name(), lease.token());
            if (rows == 0) {
                return false;
            }
            write.run();
            return true;
        }));
    }

    private void release(Lease lease) {
        jdbc.update("update job_lease set lease_until = now() where name = ? and token = ?", lease.name(), lease.token());
    }

    private boolean closed(LocalDate day) {
        return Boolean.TRUE.equals(
                jdbc.queryForObject("select exists (select 1 from daily_closing where day = ?)", Boolean.class, day));
    }

    private void save(LocalDate day, BigDecimal total, Lease lease) {
        jdbc.update("""
                insert into daily_closing (day, total, owner, token) values (?, ?, ?, ?)
                on conflict (day) do update
                   set total = excluded.total, owner = excluded.owner, token = excluded.token, closed_at = now()
                """, day, total, owner, lease.token());
    }
}
