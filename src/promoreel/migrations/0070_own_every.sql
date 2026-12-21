-- on a screen the owner's own content plays after every this many ads, sold out or not
alter table dayparts add column own_every int not null default 4 check (own_every between 1 and 4);
