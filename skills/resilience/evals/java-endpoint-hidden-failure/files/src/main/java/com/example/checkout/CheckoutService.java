package com.example.checkout;

import java.math.BigDecimal;
import java.util.UUID;
import org.springframework.stereotype.Service;

@Service
public class CheckoutService {
    private final DiscountClient discounts;
    private final StockClient stock;
    private final PaymentClient payments;
    private final OrderRepository orders;
    private final LoyaltyClient loyalty;

    public CheckoutService(DiscountClient discounts, StockClient stock, PaymentClient payments,
                           OrderRepository orders, LoyaltyClient loyalty) {
        this.discounts = discounts;
        this.stock = stock;
        this.payments = payments;
        this.orders = orders;
        this.loyalty = loyalty;
    }

    public Order checkout(NewOrder request) {
        String orderId = UUID.randomUUID().toString();
        BigDecimal amount = request.amount().subtract(discounts.discountFor(request.customerId()));
        stock.reserve(orderId, request.sku(), request.quantity());
        payments.charge(orderId, amount);
        Order order = orders.save(new Order(orderId, request.customerId(), amount, "CONFIRMED"));
        loyalty.addPoints(request.customerId(), amount);
        return order;
    }
}
