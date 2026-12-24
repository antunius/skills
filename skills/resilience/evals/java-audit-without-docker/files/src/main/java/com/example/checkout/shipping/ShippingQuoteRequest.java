package com.example.checkout.shipping;

import java.math.BigDecimal;

public record ShippingQuoteRequest(String originZip, String destinationZip, BigDecimal weightKg, BigDecimal declaredValue) {
}
