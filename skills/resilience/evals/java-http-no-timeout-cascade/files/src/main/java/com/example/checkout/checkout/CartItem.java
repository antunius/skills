package com.example.checkout.checkout;

import java.math.BigDecimal;

public record CartItem(String sku, int quantity, BigDecimal unitPrice, BigDecimal weightKg) {
}
