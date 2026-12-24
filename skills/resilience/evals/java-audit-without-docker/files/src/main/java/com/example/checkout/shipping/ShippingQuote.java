package com.example.checkout.shipping;

import java.math.BigDecimal;

public record ShippingQuote(String service, BigDecimal amount, int deliveryDays) {
}
