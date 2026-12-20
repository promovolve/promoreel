-- A weekday or date may hold a set of the advertiser's ads, which take turns loop by loop.
alter table booking_ads drop constraint booking_ads_booking_id_weekday_day_key;
alter table booking_ads add unique nulls not distinct (booking_id, weekday, day, version_id);
