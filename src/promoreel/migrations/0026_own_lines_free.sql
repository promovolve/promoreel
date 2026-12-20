-- An org booking its own slot pays nothing: its lines are priced at 0.
alter table io_lines drop constraint io_lines_amount_check;
alter table io_lines add constraint io_lines_amount_check check (amount >= 0);
