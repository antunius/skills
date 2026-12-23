package com.example.orders.order;

import java.math.BigDecimal;
import java.util.List;

public record OrderCreatedEvent(Long orderId, String customerId, BigDecimal total, List<Item> items) {
    public record Item(String sku, int quantity) {}
}
