package com.example.fulfillment;

import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

@Repository
public class LedgerRepository {

    private final JdbcTemplate ledgerJdbc;

    public LedgerRepository(@Qualifier("ledgerJdbc") JdbcTemplate ledgerJdbc) {
        this.ledgerJdbc = ledgerJdbc;
    }

    public void saveEntry(OrderPlaced order) {
        ledgerJdbc.update("insert into ledger_entry (order_id, amount) values (?, ?)", order.orderId(), order.total());
    }

    public void saveInvoice(OrderPlaced order) {
        ledgerJdbc.update("insert into invoice (order_id, amount) values (?, ?)", order.orderId(), order.total());
    }
}
