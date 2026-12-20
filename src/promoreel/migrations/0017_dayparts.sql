-- Dayparts ("kinds" in the UI): a slot's positions and prices move onto them, painted on a
-- weekly timetable of hour cells in the slot's local time. Every slot starts as one "All day".
create table dayparts (
    id uuid primary key default gen_random_uuid(),
    slot_id uuid not null references slots (id),
    name text not null check (name <> ''),
    color text not null check (color ~ '^#[0-9a-f]{6}$'),
    positions int not null check (positions between 1 and 20),
    price_day bigint check (price_day between 1 and 999999999999),
    price_week bigint check (price_week between 1 and 999999999999),
    price_month bigint check (price_month between 1 and 999999999999),
    closed boolean not null default false,
    archived_at timestamptz,
    created_at timestamptz not null default clock_timestamp(),
    unique (slot_id, id)
);
create unique index dayparts_live_name on dayparts (slot_id, name) where archived_at is null;
create table timetable (
    slot_id uuid not null references slots (id),
    weekday int not null check (weekday between 0 and 6),  -- 0 = Monday
    hour int not null check (hour between 0 and 23),
    daypart_id uuid not null,
    primary key (slot_id, weekday, hour),
    foreign key (slot_id, daypart_id) references dayparts (slot_id, id)
);
insert into dayparts (slot_id, name, color, positions, price_day, price_week, price_month)
    select id, 'All day', '#6fa8dc', capacity, price_day, price_week, price_month from slots;
insert into timetable (slot_id, weekday, hour, daypart_id)
    select d.slot_id, w, h, d.id
    from dayparts d, generate_series(0, 6) w, generate_series(0, 23) h;
alter table bookings add column daypart_id uuid;
update bookings b set daypart_id = d.id from dayparts d where d.slot_id = b.slot_id;
alter table bookings alter column daypart_id set not null,
    add foreign key (slot_id, daypart_id) references dayparts (slot_id, id);
alter table io_lines add column daypart_id uuid;
update io_lines l set daypart_id = d.id from dayparts d where d.slot_id = l.slot_id;
alter table io_lines alter column daypart_id set not null,
    add foreign key (slot_id, daypart_id) references dayparts (slot_id, id);
alter table slots drop column capacity, drop column price_day, drop column price_week,
    drop column price_month;
