-- A frozen day keeps all 24 hours; a null hour plays own content.
alter table timetable_days alter column daypart_id drop not null;

-- Days sold before 0024 have no frozen hours: freeze them from today's template, which the old
-- lock on sold kinds kept as it was sold.
insert into timetable_days (slot_id, day, hour, daypart_id)
select h.slot_id, h.day, hr, t.daypart_id
from (
    select b.slot_id, g::date as day
    from bookings b, generate_series(b.first_day, b.last_day, interval '1 day') g
    where b.status = 'active'
    union
    select l.slot_id, g::date
    from io_lines l join ios i on i.id = l.io_id,
        generate_series(l.first_day, l.last_day, interval '1 day') g
    where i.status = 'pending'
) h
cross join generate_series(0, 23) hr
left join timetable t
    on t.slot_id = h.slot_id and t.weekday = extract(isodow from h.day)::int - 1 and t.hour = hr
where not exists (select 1 from timetable_days x where x.slot_id = h.slot_id and x.day = h.day);
