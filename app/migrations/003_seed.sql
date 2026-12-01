-- 003 — главный чат. Заводится миграцией, а не руками: на чистой базе он должен
-- появиться сам, иначе первый вход в приложение упрётся в пустой экран.

insert into chats (kind, title, ref)
select 'main', 'Главный чат', null
where not exists (select 1 from chats where kind = 'main');
