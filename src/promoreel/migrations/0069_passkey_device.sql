-- the kind of device a passkey was made on (iPhone, Mac, …), from its browser; null: unknown
alter table credentials add column device text;
