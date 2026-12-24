package com.example.orders;

import java.util.List;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.stereotype.Service;

@Service
class OrderService {
    private final PaymentClient payments;
    private final StockClient stock;
    private final KafkaTemplate<String, OrderCreated> kafka;

    OrderService(PaymentClient payments, StockClient stock, KafkaTemplate<String, OrderCreated> kafka) {
        this.payments = payments;
        this.stock = stock;
        this.kafka = kafka;
    }

    Order create(NewOrder body) {
        stock.reserve(body.sku(), new Reservation(body.quantity()));
        payments.authorize(new Charge(body.customerId(), body.amount()));
        Order order = Order.from(body);
        kafka.send("orders.created", order.id(), new OrderCreated(order.id()));
        return order;
    }

    Order get(String id) { return Order.stub(id); }

    List<Product> products() { return List.of(); }

    void reindex() { }
}
