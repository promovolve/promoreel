-- Where a brand sends its bank transfer; the operator sets it, the brand's wallet shows it.
alter table market_settings add column topup_note text not null default '';
