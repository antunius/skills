package com.example.app.outbox; // ADJUST

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Publishes the outbox to Kafka (polling). Requires @EnableScheduling.
 *
 * - "for update skip locked": several instances run the relay without picking the same row.
 * - Sets published_at only AFTER the broker's ack; a crash between the ack and the commit = publishes again
 *   (at-least-once). That is why the consumer must be idempotent (inbox by event_id).
 * - Message key = aggregate_id: events of the same aggregate go to the same partition.
 * - Ordering per aggregate with several instances: skip locked may publish event 2 before event 1 of the same
 *   aggregate. If ordering matters, run the relay in a single instance (ShedLock/leader) or version the event
 *   and discard the obsolete one in the consumer.
 * - Producer: acks=all, enable.idempotence=true, short max.block.ms/delivery.timeout.ms (a broker that is down
 *   must not hold the relay for minutes).
 * Alternatives without polling: Debezium (CDC) with the outbox event router, or Spring Modulith.
 */
@Component
public class OutboxRelay {

    private static final Logger log = LoggerFactory.getLogger(OutboxRelay.class);
    private static final int BATCH_SIZE = 100;
    private static final int MAX_BATCHES_PER_CYCLE = 50;

    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final KafkaTemplate<String, String> kafka;

    public OutboxRelay(JdbcTemplate jdbc, PlatformTransactionManager txManager, KafkaTemplate<String, String> kafka) {
        this.jdbc = jdbc;
        this.tx = new TransactionTemplate(txManager);
        this.tx.setTimeout(30); // s: a batch does not hold the locks forever
        this.kafka = kafka;
    }

    @Scheduled(fixedDelayString = "${outbox.relay.interval-ms:500}")
    public void publishPending() {
        for (int i = 0; i < MAX_BATCHES_PER_CYCLE; i++) {
            Integer published = tx.execute(status -> publishBatch());
            if (published == null || published < BATCH_SIZE) {
                return; // drained (or stopped on an error): waits for the next cycle
            }
        }
    }

    /** One batch in one transaction: locks the rows, publishes one by one waiting for the ack and marks them as published. */
    private int publishBatch() {
        List<Pending> pending = jdbc.query("""
                select id, event_id, aggregate_type, aggregate_id, event_type, payload::text as payload
                  from outbox
                 where published_at is null
                 order by id
                 limit ?
                   for update skip locked
                """,
                (rs, n) -> new Pending(rs.getLong("id"), rs.getString("event_id"), rs.getString("aggregate_type"),
                        rs.getString("aggregate_id"), rs.getString("event_type"), rs.getString("payload")),
                BATCH_SIZE);

        int published = 0;
        for (Pending p : pending) {
            try {
                var record = new ProducerRecord<String, String>(topic(p), p.aggregateId(), p.payload());
                record.headers().add("eventId", p.eventId().getBytes(StandardCharsets.UTF_8));
                record.headers().add("eventType", p.eventType().getBytes(StandardCharsets.UTF_8));
                kafka.send(record).get(10, TimeUnit.SECONDS); // waits for the ack: no ack, no mark
                jdbc.update("update outbox set published_at = now(), attempts = attempts + 1, last_error = null where id = ?",
                        p.id());
                published++;
            } catch (Exception e) {
                if (e instanceof InterruptedException) {
                    Thread.currentThread().interrupt();
                }
                // stops the batch here so as not to publish later events of the same aggregate out of order;
                // those already published in this batch stay marked (transaction commit)
                log.warn("failed to publish outbox id={} eventType={}: {}", p.id(), p.eventType(), e.toString());
                jdbc.update("update outbox set attempts = attempts + 1, last_error = ? where id = ?",
                        truncate(e.toString()), p.id());
                return -1;
            }
        }
        return published;
    }

    /** Cleanup: published more than 7 days ago, in batches. */
    @Scheduled(cron = "${outbox.cleanup-cron:0 0 3 * * *}")
    public void cleanUpPublished() {
        int removed;
        do {
            removed = jdbc.update("""
                    delete from outbox
                     where id in (select id from outbox
                                   where published_at < now() - interval '7 days'
                                   limit 1000)
                    """);
        } while (removed == 1000);
        log.info("outbox: cleanup finished");
    }

    private static String topic(Pending p) {
        return p.aggregateType() + ".events"; // ADJUST: the project's topic convention (order -> order.events)
    }

    private static String truncate(String s) {
        return s.length() <= 1000 ? s : s.substring(0, 1000);
    }

    private record Pending(long id, String eventId, String aggregateType, String aggregateId,
                           String eventType, String payload) {}
}
