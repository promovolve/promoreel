-- Milestone 2: store screens paired by code, and the QR short links that count scans.

create table pairing_codes (
    code_hash text primary key,
    slot_id uuid not null references slots (id),
    name text not null default '',
    expires_at timestamptz not null,
    used_at timestamptz
);

create table screens (
    id uuid primary key default gen_random_uuid(),
    slot_id uuid not null references slots (id),
    name text not null default '',
    token_hash text not null unique,
    paired_at timestamptz not null default now()
);

create table short_links (
    code text primary key,
    booking_id uuid not null references bookings (id),
    destination text not null,
    unique (booking_id, destination)
);

-- A scan is the link and the time: nothing about the phone or the shopper.
create table scans (
    id bigint generated always as identity primary key,
    short_code text not null references short_links (code),
    at timestamptz not null default clock_timestamp()
);
