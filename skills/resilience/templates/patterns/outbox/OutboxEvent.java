package com.example.app.outbox; // ADJUST

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import java.time.OffsetDateTime;
import java.util.UUID;
import org.hibernate.annotations.JdbcTypeCode;
import org.hibernate.type.SqlTypes;

/**
 * Outbox row (Hibernate 6 / Spring Boot 3). Save it with the JPA repository INSIDE the same
 * transaction that changes the aggregate:
 *
 * <pre>
 * &#64;Transactional
 * public Order create(NewOrder cmd) {
 *     var order = orders.save(Order.from(cmd));
 *     outbox.save(OutboxEvent.of("order", order.getId().toString(), "OrderCreated", json(order)));
 *     return order; // no kafkaTemplate.send here
 * }
 * </pre>
 */
@Entity
@Table(name = "outbox")
public class OutboxEvent {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(name = "event_id", nullable = false, unique = true, updatable = false)
    private UUID eventId;

    @Column(name = "aggregate_type", nullable = false, updatable = false)
    private String aggregateType;

    @Column(name = "aggregate_id", nullable = false, updatable = false)
    private String aggregateId;

    @Column(name = "event_type", nullable = false, updatable = false)
    private String eventType;

    @JdbcTypeCode(SqlTypes.JSON)
    @Column(name = "payload", nullable = false, columnDefinition = "jsonb", updatable = false)
    private String payload;

    @Column(name = "created_at", nullable = false, updatable = false)
    private OffsetDateTime createdAt;

    @Column(name = "published_at")
    private OffsetDateTime publishedAt;

    protected OutboxEvent() {
        // JPA
    }

    private OutboxEvent(String aggregateType, String aggregateId, String eventType, String payloadJson) {
        this.eventId = UUID.randomUUID();
        this.aggregateType = aggregateType;
        this.aggregateId = aggregateId;
        this.eventType = eventType;
        this.payload = payloadJson;
        this.createdAt = OffsetDateTime.now();
    }

    public static OutboxEvent of(String aggregateType, String aggregateId, String eventType, String payloadJson) {
        return new OutboxEvent(aggregateType, aggregateId, eventType, payloadJson);
    }

    public Long getId() { return id; }
    public UUID getEventId() { return eventId; }
    public String getAggregateType() { return aggregateType; }
    public String getAggregateId() { return aggregateId; }
    public String getEventType() { return eventType; }
    public String getPayload() { return payload; }
    public OffsetDateTime getCreatedAt() { return createdAt; }
    public OffsetDateTime getPublishedAt() { return publishedAt; }
}
