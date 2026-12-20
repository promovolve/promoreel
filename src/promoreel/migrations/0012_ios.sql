create table io_numbers (year int primary key, last int not null);
create table ios (
    id uuid primary key default gen_random_uuid(),
    brand_id uuid not null references orgs (id),
    retailer_org_id uuid not null references orgs (id),  -- the org; slots.retailer_id is the integration
    status text not null default 'draft'
        check (status in ('draft', 'pending', 'accepted', 'declined', 'expired', 'withdrawn')),
    number text unique,
    name text not null default '',
    reference text not null default '',
    note text not null default '',
    decline_reason text not null default '',
    sent_at timestamptz, starts_at timestamptz, expires_at timestamptz, decided_at timestamptz,
    created_at timestamptz not null default clock_timestamp()
);
create unique index ios_one_draft on ios (brand_id, retailer_org_id) where status = 'draft';
create index ios_retailer on ios (retailer_org_id, sent_at desc) where status <> 'draft';
create table io_lines (
    id uuid primary key default gen_random_uuid(),
    io_id uuid not null references ios (id),
    slot_id uuid not null references slots (id),
    version_id uuid not null references ad_versions (id),
    kind text not null check (kind in ('day', 'week', 'month')),
    count int not null check (count between 1 and 365),
    first_day date not null,
    last_day date not null check (last_day >= first_day),
    amount bigint not null check (amount > 0),
    offer_title text, offer_code text, coupon_days int not null default 14,
    survey boolean not null default false,
    booking_id uuid references bookings (id),
    created_at timestamptz not null default clock_timestamp()
);
create index io_lines_io on io_lines (io_id);
create table io_vars (
    io_id uuid not null references ios (id),
    name text not null,
    suggested text not null,
    accepted text,
    primary key (io_id, name)
);
