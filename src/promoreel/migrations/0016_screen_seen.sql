-- A screen's last request, and its removal: a removed screen's token stops working. Kept, not deleted,
-- because short links (and so scans) name the screen.
alter table screens add column last_seen timestamptz, add column removed_at timestamptz;
