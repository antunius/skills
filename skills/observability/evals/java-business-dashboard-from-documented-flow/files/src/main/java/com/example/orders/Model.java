package com.example.orders;

import java.math.BigDecimal;
import java.util.UUID;

record NewOrder(String customerId, String sku, int quantity, BigDecimal amount) { }
record Product(String sku, String name) { }
record OrderCreated(String orderId) { }
record Reservation(int quantity) { }
record Availability(String sku, int available) { }
record Charge(String customerId, BigDecimal amount) { }
record ChargeResult(String id, String status, String reason) { }
record Order(String id, String status) {
    static Order from(NewOrder body) { return new Order(UUID.randomUUID().toString(), "CREATED"); }
    static Order stub(String id) { return new Order(id, "CREATED"); }
}
