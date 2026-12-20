-- A store-screen line's measured day, and the screen-hours it was measured from. Rolling a day up
-- again replaces both. io_days.review_at: when a waiting day is next looked at.
alter table io_days add column review_at timestamptz;
create index io_days_review on io_days (review_at) where status = 'waiting' and review_at is not null;
create table delivery_days (
    line_id uuid not null references io_lines,
    day date not null,
    bought_s int not null, on_air_s int not null,
    loops int not null, plays int not null, file_missed int not null,
    delivered_pct int not null, refund_pct int not null, screens_delivered int not null,
    primary key (line_id, day)
);
create table delivery_hours (
    line_id uuid not null references io_lines,
    day date not null,
    hour int not null,
    screen_id uuid not null references screens,
    on_air_s int not null, loops int not null, plays int not null, file_missed int not null,
    primary key (line_id, day, hour, screen_id)
);
