-- An organisation can be suspended by the operator (read-only, no new business), leave
-- (closing, from closing_at), and be closed by the sweep once nothing is open.
alter table orgs drop constraint orgs_status_check;
alter table orgs add constraint orgs_status_check
    check (status in ('pending', 'active', 'rejected', 'suspended', 'closing', 'closed'));
alter table orgs add column closing_at timestamptz;
