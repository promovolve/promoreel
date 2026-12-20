-- A screen is named first and paired after: a pairing code points to it, and its token and pairing
-- time wait for the code. Pairing it again moves it to a new device.
delete from pairing_codes;
alter table pairing_codes drop column slot_id, drop column name,
    add column screen_id uuid not null references screens (id) on delete cascade;
alter table screens alter column token_hash drop not null,
    alter column paired_at drop not null, alter column paired_at drop default;
