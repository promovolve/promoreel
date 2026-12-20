-- Promoreel is not retail-only: the names say advertiser (was brand), owner (was retailer) and venue
-- (was store). `retailers` held an owner's integration (its key, scan page and currency), so it is
-- `integrations`. Renames only: every row stays.

alter table retailers rename to integrations;
alter table integrations rename constraint retailers_pkey to integrations_pkey;
alter table integrations rename constraint retailers_key_hash_key to integrations_key_hash_key;
alter table integrations rename constraint retailers_org_id_key to integrations_org_id_key;
alter table integrations rename constraint retailers_org_id_fkey to integrations_org_id_fkey;

alter table retailer_accounts rename to owner_accounts;
alter table owner_accounts rename constraint retailer_accounts_pkey to owner_accounts_pkey;
alter table owner_accounts rename constraint retailer_accounts_account_key to owner_accounts_account_key;
alter table owner_accounts rename constraint retailer_accounts_org_id_fkey to owner_accounts_org_id_fkey;

alter table brand_cards rename to advertiser_cards;
alter table advertiser_cards rename column brand to card_brand;  -- the card network: visa, jcb, …
alter table advertiser_cards rename constraint brand_cards_pkey to advertiser_cards_pkey;
alter table advertiser_cards rename constraint brand_cards_customer_key to advertiser_cards_customer_key;
alter table advertiser_cards rename constraint brand_cards_last4_check to advertiser_cards_last4_check;
alter table advertiser_cards rename constraint brand_cards_org_id_fkey to advertiser_cards_org_id_fkey;
alter table advertiser_cards rename constraint brand_cards_set_by_fkey to advertiser_cards_set_by_fkey;

alter table stores rename to venues;
alter table venues rename constraint stores_pkey to venues_pkey;
alter table venues rename constraint stores_id_org_id_key to venues_id_org_id_key;
alter table venues rename constraint stores_kind_id_fkey to venues_kind_id_fkey;
alter table venues rename constraint stores_name_check to venues_name_check;
alter table venues rename constraint stores_org_id_fkey to venues_org_id_fkey;
alter table venues rename constraint stores_about_check to venues_about_check;
alter table venues rename constraint stores_prefecture_check to venues_prefecture_check;

alter table ios rename column brand_id to advertiser_id;
alter table ios rename column retailer_org_id to owner_org_id;
alter table ios rename constraint ios_brand_id_fkey to ios_advertiser_id_fkey;
alter table ios rename constraint ios_retailer_org_id_fkey to ios_owner_org_id_fkey;
alter index ios_retailer rename to ios_owner;

alter table slots rename column retailer_id to integration_id;
alter table slots rename constraint slots_retailer_id_fkey to slots_integration_id_fkey;

alter table screens rename column store_id to venue_id;
alter table screens rename constraint screens_store_id_fkey to screens_venue_id_fkey;

alter table stripe_payouts rename column retailer_org_id to owner_org_id;
alter table stripe_payouts rename constraint stripe_payouts_retailer_org_id_fkey to stripe_payouts_owner_org_id_fkey;

-- The sides: advertiser (was brand) and owner (was retailer). The checks come off, the rows
-- change, the checks go back under their own names.
alter table orgs drop constraint orgs_side_check;
alter table sessions drop constraint sessions_side_check;
alter table side_requests drop constraint side_requests_side_check;
update orgs set side = case side when 'brand' then 'advertiser' when 'retailer' then 'owner' else side end;
update sessions set side = case side when 'brand' then 'advertiser' when 'retailer' then 'owner' else side end;
update side_requests set side = case side when 'brand' then 'advertiser' else 'owner' end;
alter table orgs add constraint orgs_side_check check (side in ('advertiser', 'owner', 'both'));
alter table sessions add constraint sessions_side_check check (side in ('operator', 'advertiser', 'owner'));
alter table side_requests add constraint side_requests_side_check check (side in ('advertiser', 'owner'));
