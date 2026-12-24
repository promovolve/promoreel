-- After a rotation the key before it works a while longer, so the owner can change it over.
alter table integrations
    add column old_key_hash text unique,
    add column old_key_until timestamptz;
