package com.example;

import java.util.Map;

public class PriceCalculator {
    private final Map<String, Double> discounts;

    public PriceCalculator(Map<String, Double> discounts) {
        this.discounts = discounts;
    }

    public double finalPrice(String coupon, double price) {
        double discount = discounts.get(coupon);
        return price * (1 - discount);
    }
}
