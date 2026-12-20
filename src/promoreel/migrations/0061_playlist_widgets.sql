-- A playlist item is an ad or a widget (weather, weather with news): exactly one of the two.
alter table playlist alter column ad_id drop not null,
    add column widget text check (widget in ('weather', 'weather_news')),
    add check ((ad_id is null) <> (widget is null)),
    drop constraint playlist_slot_id_reel_id_ad_id_key,
    add unique nulls not distinct (slot_id, reel_id, ad_id, widget);
