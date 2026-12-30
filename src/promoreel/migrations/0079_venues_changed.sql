-- Tells the app's `listen` (push.py) that what an advertiser's search lists may have changed;
-- Postgres sends it on commit, once however many rows. Triggers, so no write can forget it.
create function venues_changed() returns trigger language plpgsql as $$
begin
    perform pg_notify('promoreel_venues', '');
    return null;
end $$;

create trigger venues_changed after insert or update or delete on venues
    for each statement execute function venues_changed();
create trigger venues_changed after insert or update or delete on slots
    for each statement execute function venues_changed();
create trigger venues_changed after insert or update or delete on dayparts
    for each statement execute function venues_changed();
create trigger venues_changed after insert or update or delete on timetable
    for each statement execute function venues_changed();
create trigger venues_changed after insert or update or delete on timetable_days
    for each statement execute function venues_changed();
create trigger venues_changed after insert or update or delete on bookings
    for each statement execute function venues_changed();
create trigger venues_changed after update or delete on orgs
    for each statement execute function venues_changed();
create trigger venues_changed after insert or update or delete on sites
    for each statement execute function venues_changed();
create trigger venues_changed after insert or update or delete on slot_sites
    for each statement execute function venues_changed();
-- a pending order holds its days' hours; its drafts and texts change nothing
create trigger venues_changed after update of status on ios
    for each statement execute function venues_changed();
-- a screen writes that it is there every few seconds, and renews its key
create trigger venues_changed after insert or delete on screens
    for each statement execute function venues_changed();
create trigger venues_changed_row after update on screens for each row
    when ((old.venue_id, old.removed_at, old.token_hash is null)
        is distinct from (new.venue_id, new.removed_at, new.token_hash is null))
    execute function venues_changed();
