-- The addresses a screen may connect from: no rows allows every address. Each change is logged
-- for the operator; refused attempts are counted per screen and address.
alter table screens add column last_ip inet;
create table screen_networks (
    screen_id uuid not null references screens,
    network cidr not null,
    added_at timestamptz not null,
    primary key (screen_id, network)
);
create table screen_network_changes (
    id bigserial primary key,
    screen_id uuid not null references screens,
    action text not null check (action in ('add', 'remove')),
    network cidr not null,
    by_user uuid not null,
    at timestamptz not null
);
create table screen_refused (
    screen_id uuid not null references screens,
    ip inet not null,
    last_at timestamptz not null,
    tries int not null,
    primary key (screen_id, ip)
);
