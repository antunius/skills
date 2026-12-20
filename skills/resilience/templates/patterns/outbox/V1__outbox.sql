-- Transactional outbox. Copie para db/migration e renomeie para a próxima versão.  -- AJUSTE
-- O serviço grava o evento AQUI na mesma transação da mudança de estado; o OutboxRelay publica depois.

create table outbox (
    id             bigserial    primary key,          -- ordem de publicação
    event_id       uuid         not null unique,      -- vai no header; o consumidor deduplica por ele (inbox)
    aggregate_type varchar(100) not null,             -- ex.: pedido -> define o tópico
    aggregate_id   varchar(100) not null,             -- chave da mensagem: ordem por agregado na partição
    event_type     varchar(100) not null,             -- ex.: PedidoCriado
    payload        jsonb        not null,
    created_at     timestamptz  not null default now(),
    published_at   timestamptz,                       -- null = pendente
    attempts       integer      not null default 0,
    last_error     text
);

-- pendentes: índice parcial pequeno, é o que o relay lê a cada ciclo
create index ix_outbox_pendentes on outbox (id) where published_at is null;
-- limpeza dos publicados
create index ix_outbox_published_at on outbox (published_at) where published_at is not null;
