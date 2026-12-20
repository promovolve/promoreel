-- A venue's type, from a list the operator edits (each type named in Japanese and English), shown
-- in the order added. Deleting a type leaves its venues with none.
create table venue_kinds (
    id uuid primary key default gen_random_uuid(),
    seq bigint generated always as identity,
    ja text not null check (ja <> ''),
    en text not null check (en <> '')
);
insert into venue_kinds (ja, en) values
    ('小売店', 'Retail'), ('飲食店', 'Restaurant'), ('学校', 'School'),
    ('公共施設', 'Public facility'), ('交通・駅', 'Station and transport'), ('オフィス', 'Office'),
    ('その他', 'Other');
alter table stores add column kind_id uuid references venue_kinds on delete set null;
update stores set kind_id = (select id from venue_kinds where en = case kind
    when 'restaurant' then 'Restaurant' when 'other' then 'Other' else 'Retail' end)
    where kind is not null;
alter table stores drop column kind;
alter table stores rename column kind_id to kind;
