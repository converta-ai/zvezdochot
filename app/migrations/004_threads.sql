-- 004 — ветки переписки вместо одного «главного чата».
--
-- Каждая ветка привязана к собеседнику (agent) и помнит выбранную модель.
-- Прежний seed-чат kind='main' переводится в обычную ветку с Оркестратором:
-- отдельной сущности «главный чат» больше нет, в меню это просто вход на экран.

alter table chats add column if not exists model text;
alter table chats add column if not exists agent text;

update chats set agent = coalesce(agent, 'orchestrator') where agent is null;
update chats set kind = 'agent', title = 'Оркестратор'
 where kind = 'main';

-- Собеседник обязателен: ветка без него не открывается ни к кому.
alter table chats alter column agent set not null;

create index if not exists chats_recent_idx
    on chats (coalesce(last_message_at, created_at) desc);
