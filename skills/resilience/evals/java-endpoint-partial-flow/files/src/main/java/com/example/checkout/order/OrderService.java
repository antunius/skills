package com.example.checkout.order;

import com.example.checkout.partners.EmailClient;
import com.example.checkout.partners.DeliveryClient;
import com.example.checkout.partners.StockClient;
import com.example.checkout.partners.PaymentClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class OrderService {

    private final OrderRepository orders;
    private final StockClient stock;
    private final PaymentClient payment;
    private final DeliveryClient delivery;
    private final EmailClient email;

    public OrderService(OrderRepository orders, StockClient stock, PaymentClient payment,
                         DeliveryClient delivery, EmailClient email) {
        this.orders = orders;
        this.stock = stock;
        this.payment = payment;
        this.delivery = delivery;
        this.email = email;
    }

    @Transactional
    public Order checkout(NewOrder newOrder) {
        Order order = orders.save(new Order(newOrder.sku(), newOrder.quantity(), newOrder.amount()));

        stock.reserve(order.getId(), newOrder.sku(), newOrder.quantity());
        payment.charge(order.getId(), newOrder.amount());
        delivery.schedule(order.getId(), newOrder.zip());
        email.confirm(order.getId(), newOrder.email());

        order.setStatus("CONFIRMED");
        return order;
    }
}
