-- Откат 020. Требует, чтобы карточек с source='mail' не осталось: иначе
-- constraint не примет существующие строки и откат честно упадёт.
alter table library_files drop constraint if exists library_files_source_check;
alter table library_files add constraint library_files_source_check
    check (source in ('upload', 'chat', 'agent'));
