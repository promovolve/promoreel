alter table ads add column current_version uuid references ad_versions (id);

create table playlist (
    id uuid primary key default gen_random_uuid(),
    slot_id uuid not null references slots (id),
    ad_id uuid not null references ads (id),
    position int not null,
    starts time,
    ends time,
    unique (slot_id, ad_id),
    check ((starts is null) = (ends is null)),
    check (ends > starts)
);

-- ads made before this: their latest version is the current one
update ads set current_version = v.id
from (select distinct on (ad_id) ad_id, id from ad_versions order by ad_id, created_at desc, id) v
where v.ad_id = ads.id;
