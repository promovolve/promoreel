-- Coupon till amounts are in the installation's one currency: no per-owner currency to record.
alter table integrations drop column currency;
alter table scans drop column used_currency;
