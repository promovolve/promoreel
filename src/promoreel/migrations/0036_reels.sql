-- Own content in several reels: each painted on the timetable's own-content hours. A playlist
-- row with no reel, and an own hour with no reel, is the slot's default reel.
create table reels (
    id uuid primary key default gen_random_uuid(),
    slot_id uuid not null references slots (id),
    name text not null,
    color text not null,
    created_at timestamptz not null default now(),
    unique (slot_id, name),
    unique (slot_id, id)
);
create table reel_hours (
    slot_id uuid not null references slots (id),
    weekday int not null check (weekday between 0 and 6),  -- 0 = Monday
    hour int not null check (hour between 0 and 23),
    reel_id uuid not null,
    primary key (slot_id, weekday, hour),
    foreign key (slot_id, reel_id) references reels (slot_id, id) on delete cascade
);
alter table playlist add column reel_id uuid,
    add foreign key (slot_id, reel_id) references reels (slot_id, id) on delete cascade,
    drop constraint playlist_slot_id_ad_id_key,
    add unique nulls not distinct (slot_id, reel_id, ad_id);
