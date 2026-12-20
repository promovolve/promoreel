-- A screen's token is replaced once a day; the one before it works until the device uses the new
-- one, so a lost reply doesn't unpair it, and a copy stops working.
alter table screens add column prev_token_hash text unique, add column token_at timestamptz;
update screens set token_at = paired_at;
