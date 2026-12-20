-- Staff viewing an organisation's pages read-only (view-as): the session shows that
-- organisation, and every view is kept: who looked at which organisation, and when.
alter table sessions add column viewing uuid references orgs on delete set null;
create table staff_views (
    id bigint generated always as identity primary key,
    staff_id uuid not null references users on delete cascade,
    org_id uuid not null references orgs on delete cascade,
    started_at timestamptz not null default now(),
    ended_at timestamptz
);
create index staff_views_started on staff_views (started_at desc);
