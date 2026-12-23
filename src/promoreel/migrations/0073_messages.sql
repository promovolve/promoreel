-- What the operator puts on every screen (no org), or an owner on its own (one venue's, or all of them), until
-- it ends or is stopped. A deleted venue takes its message with it: it must not become one for every venue.
create table messages (
    id uuid primary key default gen_random_uuid(),
    org_id uuid references orgs (id) on delete cascade,
    venue_id uuid references venues (id) on delete cascade,
    kind text not null check (kind in ('danger', 'caution', 'info')), -- its design on the screen
    text text not null check (length(text) between 1 and 200),
    full_screen boolean not null, -- else a strip under the ads
    sent_by uuid references users (id) on delete set null,
    created_at timestamptz not null,
    ends_at timestamptz not null,
    stopped_at timestamptz,
    check (venue_id is null or org_id is not null)
);
-- which screens have fetched it
create table message_receipts (
    message_id uuid not null references messages (id) on delete cascade,
    screen_id uuid not null references screens (id) on delete cascade,
    at timestamptz not null,
    primary key (message_id, screen_id)
);
