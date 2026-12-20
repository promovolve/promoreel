-- A brand's card, saved on Stripe's page (payments.py): Stripe's ids and what Promoreel shows of it.
-- No card number, expiry or holder is ever here.
create table brand_cards (
    org_id uuid primary key references orgs on delete cascade,
    customer text not null unique,          -- Stripe's customer for this brand
    checkout text,                          -- the card page last sent to; only its return saves
    payment_method text,                    -- the saved card, as Stripe names it
    brand text,                             -- visa, jcb, …
    last4 text check (last4 ~ '^[0-9]{4}$'),
    set_by uuid references users on delete set null,
    set_at timestamptz
);
