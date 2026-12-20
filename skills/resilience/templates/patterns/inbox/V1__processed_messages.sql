-- Inbox / idempotent consumer. Copie para db/migration e renomeie para a próxima versão.  -- AJUSTE
-- O registro do eventId é gravado NA MESMA TRANSAÇÃO do efeito: ou os dois commitam, ou nenhum.
-- Reentrega (crash antes do commit do offset, rebalance, duplicata do producer) vira insert sem efeito.

create table processed_messages (
    consumer      varchar(100) not null,             -- group/listener: o mesmo evento pode ser processado por consumidores diferentes
    event_id      varchar(100) not null,             -- id único do evento (header ou campo do payload), NÃO o offset
    topic         varchar(200),
    kafka_partition integer,
    kafka_offset  bigint,
    processed_at  timestamptz  not null default now(),
    primary key (consumer, event_id)
);

create index ix_processed_messages_processed_at on processed_messages (processed_at);
-- Retenção: maior que a janela máxima de reentrega (retenção do tópico + reprocessamento manual da DLT).
