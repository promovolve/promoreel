alter table slots
    add column org_id uuid references orgs (id),
    add column status text not null default 'active' check (status in ('pending', 'active', 'rejected')),
    add column reject_reason text not null default '',
    add column capacity int not null default 1 check (capacity between 1 and 20),
    add column price_day bigint check (price_day between 1 and 999999999999),
    add column price_week bigint check (price_week between 1 and 999999999999),
    add column price_month bigint check (price_month between 1 and 999999999999);
create index slots_org on slots (org_id);
alter table retailers add column org_id uuid unique references orgs (id);
