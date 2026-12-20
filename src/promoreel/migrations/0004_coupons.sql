-- Milestone 4: a coupon per member scan, and its one use at the till.
alter table retailers add column currency text not null default 'JPY';
alter table bookings
    add column coupon_days int not null default 14 check (coupon_days between 1 and 365);
-- coupon_code: issued at the claim (member_at); used_*: the first reported use, which stands.
alter table scans
    add column coupon_code text unique,
    add column coupon_until timestamptz,
    add column used_at timestamptz,
    add column used_amount bigint check (used_amount >= 0),
    add column used_currency text,
    add column used_reported_at timestamptz;
