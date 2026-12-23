package com.example.store.discount;

import java.math.BigDecimal;

/** percentage in percentage points: 10 = 10% discount. */
public record Coupon(String code, int percentage, BigDecimal minimumAmount) {
}
