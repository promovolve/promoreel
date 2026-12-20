-- A creative that ran can't be deleted (records keep it): removing it hides it from every list.
alter table ads add column hidden_at timestamptz;
-- An owner ends a slot nothing is sold on: it leaves every list; its records stay.
alter table slots drop constraint slots_status_check,
    add constraint slots_status_check check (status in ('pending', 'active', 'rejected', 'ended'));
