-- a draft's coupon and survey as its advertiser set them; each line keeps what applies to it
alter table ios
    add column offer_title text,
    add column offer_code text,
    add column coupon_days int not null default 14,
    add column survey boolean not null default false;
