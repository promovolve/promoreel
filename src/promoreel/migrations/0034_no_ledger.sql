-- Stripe is the record of money: the prepaid wallet's ledger and the operator's payouts go.
drop table payouts, ledger_entries, ledger_transactions, ledger_accounts;
drop function ledger_txn_balanced();
alter table market_settings drop column topup_note;
