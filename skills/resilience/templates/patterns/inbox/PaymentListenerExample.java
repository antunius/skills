package com.example.app.account; // ADJUST

import com.example.app.inbox.InboxRepository; // ADJUST
import java.math.BigDecimal;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.support.KafkaHeaders;
import org.springframework.messaging.handler.annotation.Header;
import org.springframework.messaging.handler.annotation.Payload;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

/**
 * Transactional listener with an inbox. Points that matter:
 *  - @Transactional on the listener: inbox record + effect in the same database commit.
 *  - The offset is committed by the container AFTER the method returns (default AckMode; no
 *    enable-auto-commit=true and no manual ack before the effect).
 *  - Exception = database rollback + DefaultErrorHandler (retry with backoff and then DLT; see java-spring.md §4).
 *    Configure ErrorHandlingDeserializer so that invalid JSON goes to the DLT instead of blocking the partition.
 *  - Partition key = accountId (ordering per aggregate).
 */
@Component
public class PaymentListenerExample {

    private static final Logger log = LoggerFactory.getLogger(PaymentListenerExample.class);
    private static final String CONSUMER = "account-service.payments"; // ADJUST: stable across deploys

    private final InboxRepository inbox;
    private final JdbcTemplate jdbc;

    public PaymentListenerExample(InboxRepository inbox, JdbcTemplate jdbc) {
        this.inbox = inbox;
        this.jdbc = jdbc;
    }

    @KafkaListener(topics = "payments", groupId = "account-service") // ADJUST
    @Transactional
    public void onPaymentApproved(@Payload PaymentApproved event,
                                  @Header(KafkaHeaders.RECEIVED_TOPIC) String topic,
                                  @Header(KafkaHeaders.RECEIVED_PARTITION) int partition,
                                  @Header(KafkaHeaders.OFFSET) long offset) {
        if (inbox.register(CONSUMER, event.eventId(), topic, partition, offset) == 0) {
            log.info("duplicate event ignored eventId={} offset={}", event.eventId(), offset);
            return; // already applied: no effect, the offset is committed normally
        }
        // effect: ledger entry + balance in the same commit as the inbox record
        jdbc.update("insert into ledger_entry (event_id, account_id, amount) values (?, ?, ?)",
                event.eventId(), event.accountId(), event.amount());
        jdbc.update("update account set balance = balance + ? where id = ?", event.amount(), event.accountId());
    }

    /**
     * Out-of-order events: besides dedupe, discard whatever is older than the current state.
     * The conditional update is atomic; 0 rows = obsolete event (or nonexistent order).
     */
    @KafkaListener(topics = "orders.status", groupId = "account-service") // ADJUST
    @Transactional
    public void onOrderStatus(@Payload OrderStatusChanged event,
                              @Header(KafkaHeaders.RECEIVED_TOPIC) String topic,
                              @Header(KafkaHeaders.RECEIVED_PARTITION) int partition,
                              @Header(KafkaHeaders.OFFSET) long offset) {
        if (inbox.register(CONSUMER + ".status", event.eventId(), topic, partition, offset) == 0) {
            return;
        }
        int rows = jdbc.update("update orders set status = ?, version = ? where id = ? and version < ?",
                event.status(), event.version(), event.orderId(), event.version());
        if (rows == 0) {
            log.info("obsolete event discarded order={} version={}", event.orderId(), event.version());
        }
    }

    public record PaymentApproved(String eventId, String accountId, BigDecimal amount) {}

    public record OrderStatusChanged(String eventId, String orderId, String status, long version) {}
}
