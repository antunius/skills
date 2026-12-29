package com.example.store;

import java.util.List;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

@Component
public class BillingJob {
    private final JdbcTemplate jdbc;
    private final PaymentGateway payment;

    public BillingJob(JdbcTemplate jdbc, PaymentGateway payment) {
        this.jdbc = jdbc;
        this.payment = payment;
    }

    // each instance claims different invoices; the gateway receives a stable key per invoice
    @Scheduled(fixedDelay = 5000)
    public void chargeDue() {
        List<Charge> claimed = jdbc.query("""
                update invoice set lease_until = now() + interval '60 seconds'
                 where id in (select id from invoice
                               where status = 'DUE' and (lease_until is null or lease_until < now())
                               order by id limit 20 for update skip locked)
                returning id, amount
                """, (rs, n) -> new Charge(rs.getString("id"), rs.getBigDecimal("amount")));
        for (Charge charge : claimed) {
            payment.charge(charge);
            // a crash before this line repeats the charge with the same Idempotency-Key: the gateway returns the stored one
            jdbc.update("update invoice set status = 'PAID' where id = ? and status = 'DUE'", charge.orderId());
        }
    }

    // repeating it on every instance changes nothing
    @Scheduled(cron = "0 0 3 * * *")
    public void deleteExpired() {
        jdbc.update("delete from invoice where status = 'CANCELLED' and created_at < now() - interval '1 year'");
    }
}
