create table customer (
    id    bigint primary key,
    email text not null unique
);

create table invoice (
    id          text primary key,
    customer_id bigint not null references customer (id),
    amount      numeric(12, 2) not null,
    status      text not null,
    lease_until timestamptz,
    created_at  timestamptz not null default now()
);

create index ix_invoice_customer on invoice (customer_id);
create index ix_invoice_status on invoice (status, created_at);
