-- A draft may name a place and a month before its ad is chosen; `ios.send` refuses a line
-- without one, so only a draft's line has none.
alter table io_lines alter column version_id drop not null;
