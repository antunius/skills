package com.example.orders.order;

import java.math.BigDecimal;
import java.util.List;

public record CreateOrderRequest(String customerId, List<Item> items) {
    public record Item(String sku, int quantity, BigDecimal unitPrice) {}
}
