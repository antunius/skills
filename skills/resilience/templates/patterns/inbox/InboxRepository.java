package com.example.app.inbox; // ADJUST

import java.time.Duration;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

/**
 * Record of messages already processed (idempotent consumer).
 *
 * {@link #register} uses insert ... on conflict do nothing: 1 = first time (apply the effect),
 * 0 = already processed (ignore). The unique key does the dedupe even with two instances processing the same
 * message at the same time: the second waits for the first one's commit and gets 0.
 */
@Repository
public class InboxRepository {

    private final JdbcTemplate jdbc;

    public InboxRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    /** MANDATORY: fails if called outside a transaction — the record must commit together with the effect. */
    @Transactional(propagation = Propagation.MANDATORY)
    public int register(String consumer, String eventId, String topic, int partition, long offset) {
        return jdbc.update("""
                insert into processed_messages (consumer, event_id, topic, kafka_partition, kafka_offset)
                values (?, ?, ?, ?, ?)
                on conflict (consumer, event_id) do nothing
                """, consumer, eventId, topic, partition, offset);
    }

    /** Periodic cleanup (call it from a @Scheduled). Retention > maximum redelivery window. */
    @Transactional
    public int cleanUpOld(Duration retention) {
        return jdbc.update("delete from processed_messages where processed_at < now() - ? * interval '1 second'",
                retention.toSeconds());
    }
}
