-- When the owner last took an ad off this booking: the advertiser's "needs you" counts a week from it.
alter table bookings add column stopped_at timestamptz;
