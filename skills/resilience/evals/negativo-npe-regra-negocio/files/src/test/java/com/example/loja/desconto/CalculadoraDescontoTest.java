package com.example.loja.desconto;

import static org.assertj.core.api.Assertions.assertThat;

import java.math.BigDecimal;
import java.util.Map;
import org.junit.jupiter.api.Test;

class CalculadoraDescontoTest {

    private final CalculadoraDesconto calculadora = new CalculadoraDesconto(Map.of(
            "NATAL10", new Cupom("NATAL10", 10, new BigDecimal("50.00")),
            "VIP25", new Cupom("VIP25", 25, BigDecimal.ZERO)));

    @Test
    void aplicaDezPorCento() {
        assertThat(calculadora.aplicar(new BigDecimal("200.00"), "natal10")).isEqualByComparingTo("180.00");
    }

    @Test
    void abaixoDoMinimoNaoDaDesconto() {
        assertThat(calculadora.aplicar(new BigDecimal("40.00"), "NATAL10")).isEqualByComparingTo("40.00");
    }

    @Test
    void semCupomMantemSubtotal() {
        assertThat(calculadora.aplicar(new BigDecimal("120.00"), null)).isEqualByComparingTo("120.00");
    }

    @Test
    void cupomDesconhecidoMantemSubtotal() {
        assertThat(calculadora.aplicar(new BigDecimal("120.00"), "NAOEXISTE")).isEqualByComparingTo("120.00");
    }
}
