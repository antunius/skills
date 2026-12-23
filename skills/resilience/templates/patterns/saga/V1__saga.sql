-- Orchestrated saga with persisted state. Copy it to db/migration and rename it to the next version.  -- ADJUST
-- The saga is born in the SAME transaction as the order (and the inbox, in a consumer). The remote steps run later.

create table saga (
    id               uuid         primary key,
    type             varchar(60)  not null,
    business_key     varchar(100) not null,           -- e.g. orderId. A repeated request or event does not open another saga
    status           varchar(20)  not null default 'RUNNING'
        check (status in ('RUNNING', 'COMPENSATING', 'COMPLETED', 'COMPENSATED', 'INTERVENTION')),
    previous_status  varchar(20),                     -- where to go back to when someone resolves the INTERVENTION
    payload          jsonb        not null,
    cancel_requested boolean      not null default false, -- only valid before the point of no return
    attempts         integer      not null default 0,     -- of the current step; reset on each advance
    next_run_at      timestamptz  not null default now(),
    deadline_at      timestamptz  not null,           -- past the deadline before the point of no return: compensates
    lease_token      uuid,                            -- who is executing it; every write checks the token
    lease_until      timestamptz,
    last_error       text,
    created_at       timestamptz  not null default now(),
    updated_at       timestamptz  not null default now(),
    unique (type, business_key)
);

-- what the worker reads on each cycle
create index ix_saga_pending on saga (next_run_at) where status in ('RUNNING', 'COMPENSATING');

create table saga_step (
    saga_id    uuid        not null references saga (id) on delete cascade,
    step       varchar(60) not null,
    -- STARTED is written BEFORE the call: after a crash it means "it may have happened"
    status     varchar(20) not null check (status in ('STARTED', 'COMPLETED', 'COMPENSATED')),
    result     text,                               -- e.g. the charge id, for the next steps
    updated_at timestamptz not null default now(),
    primary key (saga_id, step)
);

-- Alerts (observability skill):
--   select count(*) from saga where status = 'INTERVENTION';                                        -- > 0: someone must act
--   select count(*) from saga where status in ('RUNNING','COMPENSATING') and deadline_at < now() - interval '5 minutes';
