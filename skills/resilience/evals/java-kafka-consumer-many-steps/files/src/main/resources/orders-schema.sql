create table if not exists orders (id varchar(80) primary key, customer_id varchar(80) not null, total numeric(12,2) not null, status varchar(20) not null);
create table if not exists stock_movement (id bigserial primary key, order_id varchar(80) not null, sku varchar(40) not null, quantity int not null);
