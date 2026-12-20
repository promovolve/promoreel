-- A sold date keeps a copy of its 24 hours; every other date follows the weekly timetable.
create table timetable_days (
    slot_id uuid not null references slots (id),
    day date not null,
    hour smallint not null check (hour between 0 and 23),
    daypart_id uuid not null references dayparts (id),
    primary key (slot_id, day, hour)
);
