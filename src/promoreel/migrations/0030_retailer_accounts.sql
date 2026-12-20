-- A retailer's own Stripe account (payments.py): it is the seller. Stripe's id and what it
-- last said the account can do.
create table retailer_accounts (
    org_id uuid primary key references orgs on delete cascade,
    account text not null unique,
    charges boolean not null default false,
    payouts boolean not null default false,
    checked_at timestamptz
);
