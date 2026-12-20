-- Which ad a scan, an answer or a view came from: a scheduled ad's creative, or null for the
-- booking's usual ad. answers and views take it from a public address, so it isn't a reference:
-- one that isn't the advertiser's counts nowhere.
alter table short_links add column creative text references creatives (sha256),
    drop constraint short_links_unique,
    add constraint short_links_unique
        unique nulls not distinct (booking_id, screen_id, destination, creative);
alter table answers add column creative text;
alter table views add column creative text;
