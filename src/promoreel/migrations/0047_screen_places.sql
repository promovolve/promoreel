-- A screen's place: where it stands, so a slot's places are its screens'. Pairing a new screen
-- requires one (screens.check_claim). A venue with live screens isn't deleted (stores.delete);
-- its removed screens just lose it, hence nullable.
alter table screens add column store_id uuid references stores (id) on delete set null;
