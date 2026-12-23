create table orders (
    id           bigserial primary key,
    customer_id   varchar(64)    not null,
    cart_id  varchar(64)    not null,
    total        numeric(12, 2) not null,
    status       varchar(20)    not null,
    created_at    timestamp      not null default now()
);

create index idx_orders_customer on orders (customer_id);
