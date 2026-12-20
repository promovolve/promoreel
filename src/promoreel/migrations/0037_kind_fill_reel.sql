-- the reel a kind's unsold positions play; null: the default reel
alter table dayparts
  add column fill_reel_id uuid,
  add foreign key (slot_id, fill_reel_id) references reels (slot_id, id)
    on delete set null (fill_reel_id);
