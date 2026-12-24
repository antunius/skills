package com.example.app; // ADJUST

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

/** Every write can be repeated. Requires V1__step_keys.sql. The same "on conflict do nothing" goes in LedgerRepository. */
@Repository
public class OrderRepository {

    private final JdbcTemplate ordersJdbc;

    public OrderRepository(JdbcTemplate ordersJdbc) {
        this.ordersJdbc = ordersJdbc;
    }

    public boolean isCompleted(String orderId) {
        return Boolean.TRUE.equals(ordersJdbc.queryForObject(
                "select exists (select 1 from orders where id = ? and status = 'COMPLETED')", Boolean.class, orderId));
    }

    /** Order and stock are in the same database: a transaction is enough for the two, as long as nothing remote runs in it. */
    @Transactional
    public void receive(OrderPlaced order) {
        ordersJdbc.update("insert into orders (id, customer_id, total, status) values (?, ?, ?, 'RECEIVED') on conflict do nothing",
                order.orderId(), order.customerId(), order.total());
        ordersJdbc.update("insert into stock_movement (order_id, sku, quantity) values (?, ?, ?) on conflict do nothing",
                order.orderId(), order.sku(), -order.quantity());
    }

    public void markCompleted(String orderId) {
        ordersJdbc.update("update orders set status = 'COMPLETED' where id = ?", orderId);
    }
}
