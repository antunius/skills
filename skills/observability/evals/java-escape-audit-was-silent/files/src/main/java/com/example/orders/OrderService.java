package com.example.orders;

import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
import java.util.List;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.stereotype.Service;

@Service
class OrderService {
    private final PaymentClient payments;
    private final StockClient stock;
    private final KafkaTemplate<String, OrderCreated> kafka;
    private final Counter approved;
    private final Counter declined;

    OrderService(PaymentClient payments, StockClient stock, KafkaTemplate<String, OrderCreated> kafka,
                 MeterRegistry registry) {
        this.payments = payments;
        this.stock = stock;
        this.kafka = kafka;
        this.approved = Counter.builder("payments.charges").tag("result", "approved").register(registry);
        this.declined = Counter.builder("payments.charges").tag("result", "declined").register(registry);
    }

    Order create(NewOrder body) {
        stock.reserve(body.sku(), new Reservation(body.quantity()));
        ChargeResult charge = payments.authorize(new Charge(body.customerId(), body.amount()));
        if ("FAILED".equals(charge.status())) {
            declined.increment();
            throw new ChargeDeclinedException(charge.id());
        }
        approved.increment();
        Order order = Order.from(body);
        kafka.send("orders.created", order.id(), new OrderCreated(order.id()));
        return order;
    }

    Order get(String id) { return Order.stub(id); }

    List<Product> products() { return List.of(); }

    void reindex() { }
}
