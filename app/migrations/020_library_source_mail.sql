-- 020 — источник «mail» у карточек библиотеки (постановка владельца 05–06.09.2026,
-- почтовый контур). Тело письма кладётся в библиотеку обычной карточкой, в строке
-- inbox остаётся только body_ref: второй склад файлов пришлось бы сводить с первым.

alter table library_files drop constraint if exists library_files_source_check;
alter table library_files add constraint library_files_source_check
    check (source in ('upload', 'chat', 'agent', 'mail'));
