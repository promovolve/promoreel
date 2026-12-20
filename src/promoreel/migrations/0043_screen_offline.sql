-- When a store screen had no connection, and what it played meanwhile: its saved list ('saved'), only the
-- store's own videos once that list was out of date ('own'), or nothing ('none'). The screen sends them once
-- online; its id for each makes a resent batch harmless.
create table screen_offline (
    screen_id uuid not null references screens (id) on delete cascade,
    id uuid not null,
    kind text not null check (kind in ('saved', 'own', 'none')),
    started_at timestamptz not null,
    ended_at timestamptz not null,
    check (ended_at >= started_at),
    primary key (screen_id, id)
);
