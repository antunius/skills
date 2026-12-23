-- Idempotency key for endpoints with an effect (POST/PATCH). Copy to src/main/resources/db/migration/
-- and rename to the next version of the project's Flyway/Liquibase.  -- ADJUST
--
-- The PRIMARY KEY (scope, idem_key) is the lock: two requests with the same key do not get past the insert at the
-- same time. Never replace this with "select ... and then insert" (race).

create table idempotency_key (
    scope           varchar(100) not null,               -- endpoint/client: avoids key collisions between operations
    idem_key        varchar(200) not null,               -- value of the Idempotency-Key header
    request_hash    char(64)     not null,               -- SHA-256 of the canonical payload; same key + another payload = 422
    status          varchar(20)  not null check (status in ('IN_PROGRESS', 'DONE')),
    response_status integer,                             -- stored response: the retry receives exactly the same one
    response_body   text,
    locked_at       timestamptz,                         -- start of IN_PROGRESS; lease to recover after a crash
    created_at      timestamptz  not null default now(),
    expires_at      timestamptz  not null,               -- TTL (e.g. 24 h); after that the key can be reused
    primary key (scope, idem_key)
);

create index ix_idempotency_key_expires_at on idempotency_key (expires_at);

-- Mandatory complement: BUSINESS unique on the effect (the key protects the retry; the constraint protects the domain).
-- alter table charge add constraint uq_charge_order unique (order_id);   -- ADJUST
