package com.example.app.job; // ADJUST

import java.math.BigDecimal;
import java.util.List;
import javax.sql.DataSource;
import net.javacrumbs.shedlock.core.LockProvider;
import net.javacrumbs.shedlock.provider.jdbctemplate.JdbcTemplateLockProvider;
import net.javacrumbs.shedlock.spring.annotation.EnableSchedulerLock;
import net.javacrumbs.shedlock.spring.annotation.SchedulerLock;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Level 2: one instance at a time runs the whole job (ShedLock). Requires @EnableScheduling and, in the pom:
 *   net.javacrumbs.shedlock:shedlock-spring and shedlock-provider-jdbc-template
 *   ADJUST the version: 7.x for Spring Boot 3.4 to 4.x, 6.x from 3.3, 5.x from 3.2 (compatibility table in its README).
 *
 * - One owner ONLY until lockAtMostFor. A frozen instance or a slow partner outlives it, and then there are two:
 *   ShedLock does not stop the first one. Hence the key at the partner and the conditional update below.
 * - The instance dies: nobody runs the job until lockAtMostFor passes.
 *
 * Do NOT use to protect a value that a late owner may overwrite (LeasedJobExample), nor when the work divides into rows:
 * ClaimedJobExample needs no lock and all instances work.
 */
@Component
public class ShedLockJobExample {

    private static final Logger log = LoggerFactory.getLogger(ShedLockJobExample.class);

    @Configuration
    @EnableSchedulerLock(defaultLockAtMostFor = "10m")
    static class LockConfig {
        @Bean
        LockProvider lockProvider(DataSource dataSource) {
            return new JdbcTemplateLockProvider(JdbcTemplateLockProvider.Configuration.builder()
                    .withJdbcTemplate(new JdbcTemplate(dataSource))
                    .usingDbTime()                       // the clocks of the instances do not matter
                    .build());
        }
    }

    record Due(long id, BigDecimal amount) {}

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final ClaimedJobExample.PaymentGateway gateway;     // ADJUST: the project's client, with timeouts

    public ShedLockJobExample(JdbcTemplate jdbc, PlatformTransactionManager txManager,
                              ClaimedJobExample.PaymentGateway gateway) {
        this.jdbc = jdbc;
        this.tx = new TransactionTemplate(txManager);
        this.gateway = gateway;
    }

    // lockAtMostFor: well above the longest measured run. lockAtLeastFor: above the clock difference between instances,
    // so that a short job is not run again by the one whose clock is late.
    @Scheduled(cron = "${billing.cron:0 0 2 * * *}")
    @SchedulerLock(name = "billing", lockAtMostFor = "${billing.lock-at-most:30m}", lockAtLeastFor = "${billing.lock-at-least:1m}")
    public void chargeDue() {
        List<Due> due = jdbc.query("select id, amount from invoice where status = 'DUE' order by id",
                (rs, n) -> new Due(rs.getLong("id"), rs.getBigDecimal("amount")));
        for (Due d : due) {
            String chargeId;
            try {
                chargeId = gateway.charge("invoice-" + d.id(), d.amount());           // stable Idempotency-Key
            } catch (RuntimeException e) {
                // one bad invoice does not stop the others; it stays DUE for the next run, with the same key.
                // Alert on invoices DUE for more than one run: here nothing gives up by itself
                log.error("invoice {}: charge failed", d.id(), e);
                continue;
            }
            tx.executeWithoutResult(s -> {
                if (jdbc.update("update invoice set status = 'PAID' where id = ? and status = 'DUE'", d.id()) == 1) {
                    jdbc.update("insert into ledger_entry (invoice_id, amount, charge_id) values (?, ?, ?)",
                            d.id(), d.amount(), chargeId);
                }
            });
        }
    }
}
