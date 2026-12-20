alter table orgs drop constraint orgs_side_check;
alter table orgs add constraint orgs_side_check check (side in ('brand', 'retailer', 'both'));
alter table orgs add column house boolean not null default false;
create unique index orgs_one_house on orgs (house) where house;

alter table sessions add column side text check (side in ('operator', 'brand', 'retailer'));

create table side_requests (
    id uuid primary key default gen_random_uuid(),
    org_id uuid not null references orgs on delete cascade,
    side text not null check (side in ('brand', 'retailer')),
    message text not null default '' check (length(message) <= 500),
    status text not null default 'pending' check (status in ('pending', 'approved', 'rejected')),
    reject_reason text not null default '',
    requested_by uuid references users on delete set null,
    reviewed_by uuid references users on delete set null,
    reviewed_at timestamptz,
    created_at timestamptz not null default now()
);
create unique index side_requests_one_pending on side_requests (org_id) where status = 'pending';
