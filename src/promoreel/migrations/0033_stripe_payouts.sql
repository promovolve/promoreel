-- What the sweep paid each retailer out of its Stripe balance (settlement.pay_out): Stripe's
-- payout id and the day Stripe expects it in the bank.
create table stripe_payouts (
    id text primary key,
    retailer_org_id uuid not null references orgs on delete cascade,
    amount bigint not null check (amount > 0),
    arrival date,
    created_at timestamptz not null default now()
);
