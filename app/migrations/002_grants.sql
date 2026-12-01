-- 002 — права роли platform.
-- Миграции идут под суперпользователем: у роли platform statement_timeout=5s
-- , и построение индексов под ней оборвалось бы без внятной причины.

grant usage on schema public to platform;
grant select, insert, update, delete on all tables in schema public to platform;
grant usage, select on all sequences in schema public to platform;

alter default privileges in schema public
    grant select, insert, update, delete on tables to platform;
alter default privileges in schema public
    grant usage, select on sequences to platform;
