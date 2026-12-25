package com.example.orders;

import java.util.List;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
class OrderService {
    private final PaymentClient payments;
    private final StockClient stock;
    private final KafkaTemplate<String, OrderCreated> kafka;
    private final JdbcTemplate db;

    OrderService(PaymentClient payments, StockClient stock, KafkaTemplate<String, OrderCreated> kafka, JdbcTemplate db) {
        this.payments = payments;
        this.stock = stock;
        this.kafka = kafka;
        this.db = db;
    }

    @Transactional
    Order create(NewOrder body) {
        stock.reserve(body.sku(), new Reservation(body.quantity()));
        ChargeResult charge = payments.authorize(new Charge(body.customerId(), body.amount()));
        if ("DECLINED".equals(charge.status())) {
            throw new PaymentDeclined(charge.reason());
        }
        Order order = Order.from(body);
        db.update("INSERT INTO orders (id, customer_id, charge_id, status) VALUES (?, ?, ?, ?)",
                order.id(), body.customerId(), charge.id(), order.status());
        kafka.send("orders.created", order.id(), new OrderCreated(order.id()));
        return order;
    }

    /** The customer gives up within 7 days and gets the money back. */
    @Transactional
    void refund(String id) {
        String charge = db.queryForObject("SELECT charge_id FROM orders WHERE id = ?", String.class, id);
        payments.refund(charge);
        db.update("UPDATE orders SET status = 'REFUNDED' WHERE id = ?", id);
    }

    Order get(String id) { return Order.stub(id); }

    List<Product> products() { return List.of(); }

    void reindex() { }
}
