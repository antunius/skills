-- Inbox / idempotent consumer. Copy to db/migration and rename to the next version.  -- ADJUST
-- The eventId record is written IN THE SAME TRANSACTION as the effect: either both commit, or neither does.
-- A redelivery (crash before the offset commit, rebalance, producer duplicate) becomes an insert with no effect.

create table processed_messages (
    consumer      varchar(100) not null,             -- group/listener: the same event may be processed by different consumers
    event_id      varchar(100) not null,             -- unique event id (header or payload field), NOT the offset
    topic         varchar(200),
    kafka_partition integer,
    kafka_offset  bigint,
    processed_at  timestamptz  not null default now(),
    primary key (consumer, event_id)
);

create index ix_processed_messages_processed_at on processed_messages (processed_at);
-- Retention: longer than the maximum redelivery window (topic retention + manual reprocessing of the DLT).
