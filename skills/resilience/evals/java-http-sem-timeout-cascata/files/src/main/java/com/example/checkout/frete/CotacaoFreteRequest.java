package com.example.checkout.frete;

import java.math.BigDecimal;

public record CotacaoFreteRequest(String cepOrigem, String cepDestino, BigDecimal pesoKg, BigDecimal valorDeclarado) {
}
