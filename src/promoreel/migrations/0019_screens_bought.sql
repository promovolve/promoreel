alter table io_lines add column screens int check (screens > 0);
update io_lines l set screens = c.n
from (select slot_id, count(*)::int n from screens where removed_at is null group by slot_id) c,
     slots s, ios i
where c.slot_id = l.slot_id and s.id = l.slot_id and i.id = l.io_id
  and s.placement = 'screen' and i.status in ('pending', 'accepted');
