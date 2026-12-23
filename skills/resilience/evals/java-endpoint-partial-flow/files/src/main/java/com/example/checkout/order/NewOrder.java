package com.example.checkout.order;

import java.math.BigDecimal;

public record NewOrder(String sku, int quantity, BigDecimal amount, String zip, String email) {
}
