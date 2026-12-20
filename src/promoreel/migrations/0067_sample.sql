-- The house's ads a screen with nothing to play shows instead (the operator picks them).
create table sample_ads (ad_id uuid primary key references ads (id) on delete cascade);
