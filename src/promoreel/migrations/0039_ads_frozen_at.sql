-- When the ad was last frozen: made into a version, or found to be one already. A save after it is
-- ahead of what plays (bookings, or the store's own screens); a save that changes nothing visible
-- and is frozen again no longer reads as ahead.
alter table ads add column frozen_at timestamptz;
update ads set frozen_at = (select max(created_at) from ad_versions v where v.ad_id = ads.id);
