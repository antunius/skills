package com.example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.util.Map;
import org.junit.jupiter.api.Test;

class PriceCalculatorTest {
    @Test
    void appliesDiscount() {
        var calc = new PriceCalculator(Map.of("BLACKFRIDAY", 0.2));
        assertEquals(80.0, calc.finalPrice("BLACKFRIDAY", 100.0), 0.001);
    }

    @Test
    void noCouponKeepsPrice() {
        var calc = new PriceCalculator(Map.of("BLACKFRIDAY", 0.2));
        assertEquals(100.0, calc.finalPrice("NONEXISTENT", 100.0), 0.001);
    }
}
