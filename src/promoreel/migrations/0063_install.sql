-- The installation's one currency and timezone, chosen on the first-run setup page; one row, never changed.
create table install (
    one boolean primary key default true check (one),
    currency text not null,
    timezone text not null,
    created_at timestamptz not null default now()
);
