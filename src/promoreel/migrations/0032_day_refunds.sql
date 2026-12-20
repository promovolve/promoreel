-- A day that goes back to the brand is refunded on the IO's charge and, apart, on the
-- application fee (payments.py): each refund's id, stored as it is made. Who cancelled a line,
-- now that no ledger posting names them.
alter table io_days add column refund text, add column fee_refund text;
alter table io_lines add column cancelled_by uuid references users on delete set null;
