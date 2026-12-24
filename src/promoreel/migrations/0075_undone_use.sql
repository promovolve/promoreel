-- The times of the uses refunds took back: the same undo, or a late retry of such a use, changes nothing.
alter table scans add column undone_uses timestamptz[] not null default '{}';
