-- A purchase's schedule: which of the advertiser's ads plays on a weekday or on one date, in place
-- of the booking's own creative (its usual ad).
create table booking_ads (
    booking_id uuid not null references bookings,
    weekday int check (weekday between 0 and 6),  -- 0 = Monday
    day date,
    version_id uuid not null references ad_versions,
    check (num_nonnulls(weekday, day) = 1),
    unique nulls not distinct (booking_id, weekday, day)
);
-- The ads the owner took off this booking: they can't be scheduled on it again.
alter table bookings add column stopped_ads uuid[] not null default '{}';
-- The advertisers an owner lets schedule their own ads, on every purchase between the two.
create table preapprovals (
    owner_org_id uuid not null references orgs,
    advertiser_id uuid not null references orgs,
    primary key (owner_org_id, advertiser_id)
);
