create table pedido (
    id           bigserial primary key,
    cliente_id   varchar(64)    not null,
    carrinho_id  varchar(64)    not null,
    total        numeric(12, 2) not null,
    status       varchar(20)    not null,
    criado_em    timestamp      not null default now()
);

create index idx_pedido_cliente on pedido (cliente_id);
