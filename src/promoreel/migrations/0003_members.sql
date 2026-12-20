-- Milestone 3: retailers that call back for a member's scan, offers on bookings, short links per
-- screen, and scans a retailer can claim for a member.

create table retailers (
    id uuid primary key default gen_random_uuid(),
    name text not null,
    scan_page text not null,
    key_hash text not null unique,
    created_at timestamptz not null default now()
);

alter table slots add column retailer_id uuid references retailers (id);

alter table bookings
    add column offer_title text,
    add column offer_code text,
    add constraint offer_code_needs_title check (offer_code is null or offer_title is not null);

-- Milestone 2's links have no screen; nulls not distinct keeps them one per (booking, destination).
alter table short_links
    add column screen_id uuid references screens (id),
    drop constraint short_links_booking_id_destination_key,
    add constraint short_links_unique unique nulls not distinct (booking_id, screen_id, destination);

-- public_id: the scan's id in the retailer's scan page URL (null on milestone 2's scans).
-- member_token: the retailer's opaque token for this one scan, kept for attribution later.
alter table scans
    add column public_id text unique,
    add column member_token text,
    add column member_at timestamptz;
