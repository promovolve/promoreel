-- Where a venue is on the map: its owner's pin, both numbers or neither.
alter table venues add column lat double precision, add column lng double precision,
  add constraint venues_pin check ((lat is null) = (lng is null));
