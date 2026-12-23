package com.example.store.discount;

import static org.assertj.core.api.Assertions.assertThat;

import java.math.BigDecimal;
import java.util.Map;
import org.junit.jupiter.api.Test;

class DiscountCalculatorTest {

    private final DiscountCalculator calculator = new DiscountCalculator(Map.of(
            "XMAS10", new Coupon("XMAS10", 10, new BigDecimal("50.00")),
            "VIP25", new Coupon("VIP25", 25, BigDecimal.ZERO)));

    @Test
    void appliesTenPercent() {
        assertThat(calculator.apply(new BigDecimal("200.00"), "xmas10")).isEqualByComparingTo("180.00");
    }

    @Test
    void belowMinimumGivesNoDiscount() {
        assertThat(calculator.apply(new BigDecimal("40.00"), "XMAS10")).isEqualByComparingTo("40.00");
    }

    @Test
    void noCouponKeepsSubtotal() {
        assertThat(calculator.apply(new BigDecimal("120.00"), null)).isEqualByComparingTo("120.00");
    }

    @Test
    void unknownCouponKeepsSubtotal() {
        assertThat(calculator.apply(new BigDecimal("120.00"), "NOSUCHCODE")).isEqualByComparingTo("120.00");
    }
}
