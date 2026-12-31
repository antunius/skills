-- Scheduled jobs on several instances. Copy to db/migration ONLY the block of the level you use, and rename it to the
-- next version.  -- ADJUST
-- Which level: references/faults/coordination.md

-- ---- the work in the example (levels 1 and 2): replace it with the project's table
create table invoice (
    id              bigint         primary key,
    amount          numeric(12, 2) not null,
    status          varchar(20)    not null default 'DUE' check (status in ('DUE', 'PAID', 'FAILED'))
);

-- The effect. The unique constraint is the first protection: however many owners there are, one entry per invoice.
create table ledger_entry (
    invoice_id bigint         not null unique references invoice (id),
    amount     numeric(12, 2) not null,
    charge_id  varchar(100)   not null,
    created_at timestamptz    not null default now()
);

-- ---- level 1: claim per item (columns on the work table)
alter table invoice
    add column owner           varchar(100),                    -- host name of who claimed it, to investigate
    add column claim_token     uuid,                            -- new on every claim; every write checks it
    add column lease_until     timestamptz,                     -- past it, another instance may claim the row
    add column attempts        integer     not null default 0,  -- counted right before each charge: a crash also counts
    add column next_attempt_at timestamptz not null default now(),
    add column last_error      text;

create index ix_invoice_due on invoice (next_attempt_at) where status = 'DUE';

-- Alert (observability skill): select count(*) from invoice where status = 'FAILED';   -- > 0: someone must act

-- ---- level 2: ShedLock (table from its documentation, for Postgres)
create table shedlock (
    name       varchar(64)  not null primary key,
    lock_until timestamp    not null,
    locked_at  timestamp    not null,
    locked_by  varchar(255) not null
);

-- ---- level 3: lease with a fencing token
create table job_lease (
    name        varchar(64)  primary key,
    owner       varchar(100) not null,
    token       bigint       not null,       -- grows on every acquisition: an old owner never matches again
    lease_until timestamptz  not null
);

-- An effect that a unique constraint does not protect: the row is overwritten, and the last one to write wins.
create table daily_closing (
    day       date           primary key,
    total     numeric(14, 2) not null,
    owner     varchar(100)   not null,
    token     bigint         not null,
    closed_at timestamptz    not null default now()
);
