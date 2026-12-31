-- For lease-expires-mid-job.yaml, which applies it by itself. ONLY in the test database, never in a migration.
-- Every result the job writes is logged, and it is "late" when who wrote is no longer the last one to acquire the work.
-- application_name is the host name of the instance: docker-compose.app.yaml sets it.
create table if not exists job_write_log (
    key    text not null, writer text not null, late boolean not null, at timestamptz not null default clock_timestamp()
);

-- ADJUST: keep only the blocks of the tables that the job writes to.

-- level 3 (and any lease table with an owner)
create or replace function log_closing() returns trigger language plpgsql as $$
begin
    insert into job_write_log (key, writer, late)
    select 'closing-' || new.day, current_setting('application_name'),
           not exists (select 1 from job_lease where name = 'daily-closing' and owner = current_setting('application_name'));
    -- ShedLock:      from shedlock where name = 'billing' and locked_by = current_setting('application_name')
    return new;
end $$;
drop trigger if exists log_closing on daily_closing;
create trigger log_closing after insert or update on daily_closing for each row execute function log_closing();

-- level 1: the owner is in the row itself
create or replace function log_invoice() returns trigger language plpgsql as $$
begin
    insert into job_write_log (key, writer, late)
    values ('invoice-' || new.id, current_setting('application_name'), old.owner is distinct from current_setting('application_name'));
    return new;
end $$;
drop trigger if exists log_invoice on invoice;
create trigger log_invoice after update of status on invoice for each row when (new.status = 'PAID') execute function log_invoice();
