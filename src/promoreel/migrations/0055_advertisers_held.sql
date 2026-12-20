-- a kind's positions are how many advertisers share it; null holds it: nothing sells until set
alter table dayparts alter column positions drop not null;
