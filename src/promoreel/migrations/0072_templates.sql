-- Slide shows an organisation keeps to start its next ones from: whole Cuelay projects.
create table slide_templates (
    id uuid primary key default gen_random_uuid(),
    org_id uuid not null references orgs (id),
    name text not null check (length(name) between 1 and 100),
    project text not null,
    created_at timestamptz not null default clock_timestamp()
);
create index slide_templates_org on slide_templates (org_id, created_at desc);
