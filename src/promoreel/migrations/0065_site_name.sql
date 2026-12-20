-- The installation's own name, set up first and changeable, and its logo (a /media/ path).
alter table install add column name text not null, add column logo text;
