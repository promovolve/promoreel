alter table bookings add column vars jsonb not null default '{}'::jsonb;
