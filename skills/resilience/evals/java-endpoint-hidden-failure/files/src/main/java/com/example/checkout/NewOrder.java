package com.example.checkout;

import java.math.BigDecimal;

public record NewOrder(String customerId, String sku, int quantity, BigDecimal amount) {
}
