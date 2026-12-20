create table library (
    id uuid primary key default gen_random_uuid(),
    org_id uuid not null references orgs (id),
    sha256 text not null,
    ext text not null,
    kind text not null check (kind in ('video', 'image')),
    name text not null,
    width integer not null,
    height integer not null,
    duration double precision,
    size bigint not null,
    created_at timestamptz not null default now(),
    foreign key (sha256, ext) references assets (sha256, ext),
    unique (org_id, sha256, ext)
);
create index library_org on library (org_id, created_at desc, id desc);

alter table ad_versions alter column tag drop not null;
