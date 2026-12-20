package com.example.checkout.checkout;

import java.math.BigDecimal;

public record ItemCarrinho(String sku, int quantidade, BigDecimal precoUnitario, BigDecimal pesoKg) {
}
