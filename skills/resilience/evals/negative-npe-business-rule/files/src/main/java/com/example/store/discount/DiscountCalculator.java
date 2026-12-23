package com.example.store.discount;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.Map;

public class DiscountCalculator {

    private final Map<String, Coupon> coupons;

    public DiscountCalculator(Map<String, Coupon> coupons) {
        this.coupons = coupons;
    }

    public BigDecimal apply(BigDecimal subtotal, String couponCode) {
        Coupon coupon = coupons.get(couponCode.toUpperCase());

        if (subtotal.compareTo(coupon.minimumAmount()) < 0) {
            return subtotal;
        }

        BigDecimal factor = BigDecimal.valueOf(coupon.percentage())
                .divide(BigDecimal.valueOf(10), 4, RoundingMode.HALF_UP);
        BigDecimal discount = subtotal.multiply(factor);
        return subtotal.subtract(discount).setScale(2, RoundingMode.HALF_UP);
    }
}
