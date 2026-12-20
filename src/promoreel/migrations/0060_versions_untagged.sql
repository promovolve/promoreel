-- A version's tag was the CLI's label; nothing writes it any more.
alter table ad_versions drop column tag;
