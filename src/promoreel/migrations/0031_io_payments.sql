-- An IO's money on Stripe (payments.py): the hold on the brand's card, made at send on the
-- retailer's account; the application fee is set at accept. A card hold lasts about 7 days, so
-- the reply deadline is at most 6.
alter table ios
    add column payment_intent text unique,
    add column stripe_account text,
    add column application_fee text;
alter table market_settings
    drop constraint market_settings_offer_deadline_h_check,
    add constraint market_settings_offer_deadline_h_check
        check (offer_deadline_h between 1 and 144);
