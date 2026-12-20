-- Milestone 1: slots, the creatives ingested from Cuelay exports, and the operator's bookings.

create table slots (
    id uuid primary key default gen_random_uuid(),
    name text not null check (name <> ''),
    timezone text not null default 'Asia/Tokyo',
    created_at timestamptz not null default now()
);

create table creatives (
    sha256 text primary key check (sha256 ~ '^[0-9a-f]{64}$'),
    video_url text not null,
    click_through text,
    ad_parameters text not null,
    creative jsonb not null,
    created_at timestamptz not null default now()
);

create table bookings (
    id uuid primary key default gen_random_uuid(),
    slot_id uuid not null references slots (id),
    creative text not null references creatives (sha256),
    first_day date not null,
    last_day date not null check (last_day >= first_day),
    status text not null default 'active' check (status in ('active', 'cancelled')),
    -- clock_timestamp, not now(): two bookings made in one transaction still have an order
    created_at timestamptz not null default clock_timestamp()
);
create index bookings_active_slot_id on bookings (slot_id) where status = 'active';
