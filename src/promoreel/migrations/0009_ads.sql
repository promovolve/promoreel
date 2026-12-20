create table ads (
    id uuid primary key default gen_random_uuid(),
    org_id uuid not null references orgs (id),
    name text not null,
    project text not null default '',
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index ads_org on ads (org_id);

create table ad_versions (
    id uuid primary key default gen_random_uuid(),
    ad_id uuid not null references ads (id),
    creative text not null references creatives (sha256),
    tag text not null,
    created_at timestamptz not null default now(),
    unique (ad_id, creative)
);

create table assets (
    sha256 text not null,
    ext text not null,
    created_at timestamptz not null default now(),
    primary key (sha256, ext)
);
