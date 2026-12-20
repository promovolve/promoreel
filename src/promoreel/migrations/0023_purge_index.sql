-- The retention purge looks for rows by day alone.
create index plays_day on plays (day);
create index play_loops_day on play_loops (day);
