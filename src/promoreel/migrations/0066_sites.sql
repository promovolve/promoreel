-- An organization's web sites, verified by a token; the web slots that play on them; refused sites
-- seen by a slot; and a log of changes.
create table sites (
    id uuid primary key default gen_random_uuid(),
    org_id uuid not null references orgs on delete cascade,
    host text not null,
    token text not null,
    added_at timestamptz not null,
    verified_at timestamptz,
    removed_at timestamptz
);
create unique index sites_org_host on sites (org_id, host) where removed_at is null;

create table slot_sites (
    slot_id uuid not null references slots (id),
    site_id uuid not null references sites (id),
    added_at timestamptz not null,
    primary key (slot_id, site_id)
);

create table slot_site_refused (
    slot_id uuid not null references slots (id),
    origin text not null,
    last_at timestamptz not null,
    tries int not null,
    primary key (slot_id, origin)
);

create table site_changes (
    id bigserial primary key,
    org_id uuid not null,
    site_id uuid not null,
    slot_id uuid,
    action text not null,
    by_user uuid,
    at timestamptz not null
);
