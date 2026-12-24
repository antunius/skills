package com.example.fulfillment;

import java.math.BigDecimal;

public record OrderPlaced(String orderId, String customerId, String sku, int quantity, BigDecimal total) {
}
