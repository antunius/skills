package com.example.store.order;

import java.math.BigDecimal;
import java.time.Instant;

public record OrderResponse(Long id, String status, BigDecimal total, Instant createdAt) {
    static OrderResponse from(Order p) {
        return new OrderResponse(p.getId(), p.getStatus(), p.getTotal(), p.getCreatedAt());
    }
}
