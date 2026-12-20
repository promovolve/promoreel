create table ledger_accounts (
    id uuid primary key default gen_random_uuid(),
    owner_type text not null check (owner_type in ('brand', 'retailer', 'platform')),
    owner_id text not null,
    balance bigint not null default 0,
    created_at timestamptz not null default now(),
    unique (owner_type, owner_id)
);

create table ledger_transactions (
    id uuid primary key default gen_random_uuid(),
    kind text not null check (kind in ('topup', 'payout', 'refund', 'adjustment', 'hold', 'release', 'settlement')),
    idempotency_key text not null unique,
    memo text not null default '',
    created_by uuid,
    io_id uuid,
    created_at timestamptz not null default now()
);

create table ledger_entries (
    id bigserial primary key,
    txn_id uuid not null references ledger_transactions (id),
    account_id uuid not null references ledger_accounts (id),
    amount bigint not null check (amount <> 0)
);
create index idx_ledger_entries_account on ledger_entries (account_id);
create index idx_ledger_entries_txn on ledger_entries (txn_id);

create table payouts (
    id uuid primary key default gen_random_uuid(),
    retailer_org_id uuid not null references orgs (id),
    amount bigint not null check (amount > 0),
    status text not null default 'pending' check (status in ('pending', 'paid', 'cancelled')),
    txn_id uuid not null references ledger_transactions (id),
    external_ref text not null default '',
    created_by uuid,
    created_at timestamptz not null default now(),
    paid_at timestamptz
);

-- Raw balances are debit-positive: wallets and payables are credit-normal, never above 0.
alter table ledger_accounts
    add constraint ledger_accounts_no_overdraw check (owner_type = 'platform' or balance <= 0);

create function ledger_txn_balanced() returns trigger language plpgsql as $$
begin
    if (select sum(amount) from ledger_entries where txn_id = new.txn_id) <> 0 then
        raise exception 'ledger transaction % does not balance', new.txn_id
            using errcode = 'check_violation';
    end if;
    return null;
end $$;

create constraint trigger ledger_entries_balanced after insert or update on ledger_entries
    deferrable initially deferred for each row execute function ledger_txn_balanced();

create table market_settings (
    id int primary key check (id = 1),
    fee_pct int not null default 20 check (fee_pct between 0 and 100),
    offer_deadline_h int not null default 72 check (offer_deadline_h > 0)
);
insert into market_settings (id) values (1);
alter table ios add column fee_pct int not null default 0 check (fee_pct between 0 and 100),
                add column held bigint not null default 0 check (held >= 0);
alter table io_lines add column cancelled_from date, add column cancel_reason text not null default '';
create table io_days (
    line_id uuid not null references io_lines (id),
    day date not null,
    amount bigint not null check (amount >= 0),
    fee bigint not null check (fee between 0 and amount),
    status text not null default 'waiting' check (status in ('waiting', 'paid', 'released', 'part')),
    release_pct int not null default 0 check (release_pct between 0 and 100),
    decided_at timestamptz,
    primary key (line_id, day)
);
create index io_days_waiting on io_days (day) where status = 'waiting';
