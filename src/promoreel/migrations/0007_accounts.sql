create table users (
    id uuid primary key default gen_random_uuid(),
    email text not null unique check (email = lower(email)),
    display_name text not null default '',
    operator boolean not null default false,
    created_at timestamptz not null default now()
);

create table orgs (
    id uuid primary key default gen_random_uuid(),
    name text not null check (name <> ''),
    side text not null check (side in ('brand', 'retailer')),
    status text not null default 'pending' check (status in ('pending', 'active', 'rejected')),
    reject_reason text not null default '',
    reviewed_by uuid references users on delete set null,
    reviewed_at timestamptz,
    created_at timestamptz not null default now()
);

create table org_members (
    org_id uuid not null references orgs on delete cascade,
    user_id uuid not null unique references users on delete cascade,
    role text not null default 'member' check (role in ('admin', 'member')),
    created_at timestamptz not null default now(),
    primary key (org_id, user_id)
);

create table invites (
    token_hash text primary key,
    org_id uuid not null references orgs on delete cascade,
    created_by uuid references users on delete set null,
    expires_at timestamptz not null,
    used_at timestamptz
);

create table passkey_links (
    token_hash text primary key,
    user_id uuid not null references users on delete cascade,
    expires_at timestamptz not null,
    used_at timestamptz
);

create table credentials (
    credential_id bytea primary key,
    user_id uuid not null references users on delete cascade,
    public_key bytea not null,
    sign_count bigint not null default 0,
    created_at timestamptz not null default now(),
    last_used_at timestamptz
);

create table sessions (
    token_hash text primary key,
    user_id uuid not null references users on delete cascade,
    created_at timestamptz not null default now(),
    last_seen_at timestamptz not null default now()
);
