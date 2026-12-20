-- Survey answers: a question card's answer, and a page slot's view, per booking. Nothing about the viewer.
create table answers (
    id bigserial primary key,
    booking_id uuid not null references bookings,
    card text not null,
    choice text not null,  -- '1'..'6', or 'skip'
    at timestamptz not null default now()
);
create index answers_booking on answers (booking_id);
create table views (
    id bigserial primary key,
    booking_id uuid not null references bookings,
    at timestamptz not null default now()
);
create index views_booking on views (booking_id);
