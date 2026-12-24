create table if not exists ledger_entry (id bigserial primary key, order_id varchar(80) not null, amount numeric(12,2) not null);
create table if not exists invoice (id bigserial primary key, order_id varchar(80) not null, amount numeric(12,2) not null);
