-- The RSS or Atom feed whose headlines fill {ニュース} on the slot's boards; null: none.
alter table slots add column news_url text;
