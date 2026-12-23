-- Transactional outbox. Copy to db/migration and rename to the next version.  -- ADJUST
-- The service writes the event HERE in the same transaction as the state change; the OutboxRelay publishes it later.

create table outbox (
    id             bigserial    primary key,          -- publication order
    event_id       uuid         not null unique,      -- goes in the header; the consumer deduplicates by it (inbox)
    aggregate_type varchar(100) not null,             -- e.g. order -> defines the topic
    aggregate_id   varchar(100) not null,             -- message key: ordering per aggregate in the partition
    event_type     varchar(100) not null,             -- e.g. OrderCreated
    payload        jsonb        not null,
    created_at     timestamptz  not null default now(),
    published_at   timestamptz,                       -- null = pending
    attempts       integer      not null default 0,
    last_error     text
);

-- pending: small partial index, this is what the relay reads on each cycle
create index ix_outbox_pending on outbox (id) where published_at is null;
-- cleanup of the published ones
create index ix_outbox_published_at on outbox (published_at) where published_at is not null;
