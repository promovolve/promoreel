-- A board's text, typed by staff on お知らせ: per ad (a new version keeps it) and variable name.
create table board_values (
    ad_id uuid not null references ads (id) on delete cascade,
    name text not null,
    value text not null,
    updated_by uuid references users (id),
    updated_at timestamptz not null default now(),
    primary key (ad_id, name)
);
