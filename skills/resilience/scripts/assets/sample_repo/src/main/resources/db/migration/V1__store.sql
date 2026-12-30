create table customer (
    id    bigint primary key,
    email text not null
);

create table invoice (
    id          text primary key,
    customer_id bigint not null references customer (id),   -- RES-DB-03: Postgres does not index a foreign key
    amount      numeric(12, 2) not null,
    status      text not null,
    lease_until timestamptz,
    created_at  timestamptz not null default now()
);
