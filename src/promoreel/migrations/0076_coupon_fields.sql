-- What an owner's till needs of a coupon beyond its title and code (coupon_fields.py): the owner's list of
-- fields, and what the advertiser filled in, as agreed: [{"key", "name", "value"}].
alter table integrations add column coupon_fields jsonb not null default '[]';
alter table ios add column offer_fields jsonb not null default '[]';
alter table bookings add column offer_fields jsonb not null default '[]';
