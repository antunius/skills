package com.example.checkout.checkout;

import java.math.BigDecimal;

public record ResumoCheckout(BigDecimal subtotal, BigDecimal frete, int prazoDias, BigDecimal total) {
}
