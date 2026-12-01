-- 001 — схема приложения Max Squad v1.
--
-- Календаря здесь нет и не будет: задачи и дни живут в файлах calendar/,
-- единственный путь к ним — команда `cal`. Появление таблицы с задачами
-- в этой схеме означает, что приёмка «приложение показывает тот же день,
-- что cal today» перестала быть гарантией.

create table if not exists schema_migrations (
    version     text primary key,
    applied_at  timestamptz not null default now()
);

-- ------------------------------------------------------------------ чаты

create table if not exists chats (
    id                uuid primary key default gen_random_uuid(),
    kind              text not null check (kind in ('main', 'project', 'agent')),
    title             text not null,
    ref               text,          -- узел карты целей (goals.yml) или id агента (owners.yml)
    claude_session_id uuid,          -- сессия headless Claude Code для --resume
    created_at        timestamptz not null default now(),
    last_message_at   timestamptz
);

comment on column chats.ref is
    'для kind=project — узел из calendar/goals.yml; для kind=agent — id из calendar/owners.yml';

create table if not exists messages (
    id              bigint generated always as identity primary key,
    chat_id         uuid not null references chats(id) on delete cascade,
    role            text not null check (role in ('user', 'assistant')),
    body            text not null default '',
    status          text not null default 'done'
                    check (status in ('thinking', 'done', 'error')),
    route           text check (route in ('claude-code', 'litellm')),
    model           text,
    duration_ms     integer,
    fallback_reason text,            -- заполнен, если ответил запасной путь
    error           text,
    created_at      timestamptz not null default now()
);

create index if not exists messages_chat_created_idx on messages (chat_id, created_at);

-- ----------------------------------------------------------- уведомления

create table if not exists notifications (
    id                  bigint generated always as identity primary key,
    source              text not null,   -- агент-источник: id из calendar/owners.yml
    kind                text not null,   -- тип события
    title               text not null,
    body                text,
    link                text,
    telegram_status     text not null default 'pending'
                        check (telegram_status in ('pending', 'sent', 'failed', 'skipped')),
    telegram_message_id bigint,
    telegram_error      text,
    created_at          timestamptz not null default now()
);

create index if not exists notifications_created_idx on notifications (created_at desc);
create index if not exists notifications_pending_idx on notifications (id)
    where telegram_status = 'pending';

create table if not exists notification_reads (
    notification_id bigint not null references notifications(id) on delete cascade,
    reader          text not null default 'max',
    read_at         timestamptz not null default now(),
    primary key (notification_id, reader)
);

-- ------------------------------------------------------------ учёт вызовов

-- Закрывает требование в части приложения: расход Оркестратора
-- виден там, где его описывает docs/architecture.md, а не только внутри LiteLLM.
create table if not exists model_calls (
    id          bigint generated always as identity primary key,
    ts          timestamptz not null default now(),
    caller      text not null,          -- orchestrator, id агента
    route       text not null check (route in ('claude-code', 'litellm')),
    model       text not null,
    chat_id     uuid references chats(id) on delete set null,
    duration_ms integer,
    ok          boolean not null,
    note        text
);

create index if not exists model_calls_ts_idx on model_calls (ts desc);
