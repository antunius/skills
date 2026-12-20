package com.example.loja.desconto;

import java.math.BigDecimal;

/** percentual em pontos percentuais: 10 = 10% de desconto. */
public record Cupom(String codigo, int percentual, BigDecimal valorMinimo) {
}
