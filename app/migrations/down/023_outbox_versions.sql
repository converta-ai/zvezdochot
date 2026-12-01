drop table if exists outbox_versions;
alter table outbox drop column if exists version;
