package com.example.orders.order;

import jakarta.persistence.Entity;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import java.time.Instant;

@Entity
public class OrderHistory {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    private Long orderId;
    private String event;
    private Instant occurredAt = Instant.now();

    protected OrderHistory() {
    }

    public OrderHistory(Long orderId, String event) {
        this.orderId = orderId;
        this.event = event;
    }
}
