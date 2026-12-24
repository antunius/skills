package com.example.fulfillment;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

@Repository
public class OrderRepository {

    private final JdbcTemplate ordersJdbc;

    public OrderRepository(JdbcTemplate ordersJdbc) {
        this.ordersJdbc = ordersJdbc;
    }

    public boolean insertIfNew(OrderPlaced order) {
        return ordersJdbc.update("insert into orders (id, customer_id, total, status) values (?, ?, ?, 'RECEIVED') on conflict do nothing",
                order.orderId(), order.customerId(), order.total()) == 1;
    }

    public void decreaseStock(OrderPlaced order) {
        ordersJdbc.update("insert into stock_movement (order_id, sku, quantity) values (?, ?, ?)",
                order.orderId(), order.sku(), -order.quantity());
    }

    public void markCompleted(String orderId) {
        ordersJdbc.update("update orders set status = 'COMPLETED' where id = ?", orderId);
    }
}
