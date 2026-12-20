alter table slots add column placement text not null default 'page'
    check (placement in ('screen', 'page'));
update slots s set placement = 'screen'
    where exists (select 1 from screens x where x.slot_id = s.id and x.removed_at is null);
