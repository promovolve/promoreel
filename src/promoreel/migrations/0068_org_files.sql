-- What an org's uploads take, written where the bytes are accepted: `name` is <sha256>.<ext>
-- for a stored file, staged:<key> for room a presigned upload has reserved (given back after a
-- day if the upload never finished: `at`).
create table org_files (
    org_id uuid not null references orgs (id),
    name text not null,
    size bigint not null,
    at timestamptz not null default now(),
    primary key (org_id, name)
);
