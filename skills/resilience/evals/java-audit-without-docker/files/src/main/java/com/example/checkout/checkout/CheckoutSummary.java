package com.example.checkout.checkout;

import java.math.BigDecimal;

public record CheckoutSummary(BigDecimal subtotal, BigDecimal shipping, int deliveryDays, BigDecimal total) {
}
