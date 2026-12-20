package com.example.loja.desconto;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.Map;

public class CalculadoraDesconto {

    private final Map<String, Cupom> cupons;

    public CalculadoraDesconto(Map<String, Cupom> cupons) {
        this.cupons = cupons;
    }

    public BigDecimal aplicar(BigDecimal subtotal, String codigoCupom) {
        Cupom cupom = cupons.get(codigoCupom.toUpperCase());

        if (subtotal.compareTo(cupom.valorMinimo()) < 0) {
            return subtotal;
        }

        BigDecimal fator = BigDecimal.valueOf(cupom.percentual())
                .divide(BigDecimal.valueOf(10), 4, RoundingMode.HALF_UP);
        BigDecimal desconto = subtotal.multiply(fator);
        return subtotal.subtract(desconto).setScale(2, RoundingMode.HALF_UP);
    }
}
