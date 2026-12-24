-- One effect per order in each table that a redelivery writes again. Run each statement in the database that owns the table.
-- Before creating the constraint in production, find what is already repeated and decide what to do with it:
--   select order_id, count(*) from ledger_entry group by order_id having count(*) > 1;

-- orders database
create unique index stock_movement_once on stock_movement (order_id, sku);

-- ledger database
create unique index ledger_entry_once on ledger_entry (order_id);
create unique index invoice_once on invoice (order_id);
