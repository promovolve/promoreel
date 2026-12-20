-- A booking whose QR code opens Promoreel's survey page; that page's answers name their scan, one
-- per question per scan (page answers have none: nulls are distinct).
alter table bookings add column survey boolean not null default false;
alter table answers add column scan_id bigint references scans;
alter table answers add constraint answers_one_per_scan unique (scan_id, card);
