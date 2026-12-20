-- Plays from store screens and web embeds, one row per play; a screen's on-air seconds; its loops;
-- and the events refused, counted by reason. A web play stores no address.
create table plays (
    id uuid primary key,
    booking_id uuid references bookings,          -- null: the retailer's own content
    screen_id uuid references screens,            -- null: a web play
    loop_id uuid,
    day date not null,                            -- the slot's local day and hour when it started
    hour int not null check (hour between 0 and 23),
    started_at timestamptz not null,
    last_at timestamptz not null,
    received_at timestamptz not null,
    position real not null default 0,
    seconds int not null default 0,
    milestone int not null default 0 check (milestone between 0 and 5),  -- 1 impression .. 5 complete
    viewable boolean not null default false,
    error text check (error in ('file', 'playback')),
    ip inet,
    check (screen_id is not null or ip is null)
);
create index plays_booking_day on plays (booking_id, day);
create index plays_loop on plays (loop_id);
create table play_loops (
    id uuid primary key,
    screen_id uuid not null references screens,
    day date not null,
    hour int not null check (hour between 0 and 23),
    started_at timestamptz not null,
    finished boolean not null default false
);
create index play_loops_screen_day on play_loops (screen_id, day);
create table screen_air (
    screen_id uuid not null references screens,
    day date not null,
    hour int not null check (hour between 0 and 23),
    seconds bit(3600) not null,                   -- one bit per second, so repeats can't add up
    primary key (screen_id, day, hour)
);
create table play_rejects (
    screen_id uuid not null references screens,
    day date not null,
    reason text not null,
    n int not null,
    primary key (screen_id, day, reason)
);
