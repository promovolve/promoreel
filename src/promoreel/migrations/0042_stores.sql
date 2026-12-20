-- A retailer's shops, so brands can browse where a store-screen slot plays; every field but the
-- name is optional. Only a screen slot is in a store, and only in one of its own org's.
create table stores (
    id uuid primary key default gen_random_uuid(),
    org_id uuid not null references orgs on delete cascade,
    name text not null check (name <> ''),
    prefecture smallint check (prefecture between 1 and 47),
    city text not null default '',
    street text not null default '',
    kind text check (kind in ('supermarket', 'convenience', 'drugstore', 'department', 'home',
                              'electronics', 'books', 'restaurant', 'other')),
    photo text,
    about text not null default '' check (length(about) <= 400),
    created_at timestamptz not null default now(),
    unique (id, org_id)
);
alter table slots add column store_id uuid,
    add foreign key (store_id, org_id) references stores (id, org_id) on delete set null (store_id),
    add check (store_id is null or placement = 'screen');
