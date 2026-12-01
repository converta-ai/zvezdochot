-- 015 — work_items: единый датасет экранов v2 «Календарь» и «Утверждение»
-- (этап 1 «Фундамент», решения владельца 03–04.09.2026, шаг 5).
--
-- Только схема и API, экранов нет. Существующие таблицы не меняются:
-- approvals (010) остаётся очередью файлов из outbox v1; work_items —
-- единица контента v2 (статья, пост, видео, страница, отчёт), которую агент
-- заявляет заранее, а владелец утверждает, планирует и публикует.
-- Календарь по-прежнему живёт в файлах: calendar_task_id — ссылка на T-xxxx,
-- а не копия задачи. library_ref — карточка библиотеки с готовым материалом.

create table if not exists work_items (
    id               uuid primary key default gen_random_uuid(),
    project          text,                      -- имя проекта из CANON_DIR/Projects/*
    agent_source     text not null,             -- id агента-источника (hermes-copywriter …)
    kind             text not null
                     check (kind in ('article', 'post', 'video', 'page', 'report', 'other')),
    status           text not null default 'draft'
                     check (status in ('draft', 'pending_approval', 'approved', 'rejected',
                                       'scheduled', 'published')),
    title            text not null,             -- без заголовка карточку не показать
    planned_date     date,
    planned_hour     smallint check (planned_hour between 0 and 23),
    calendar_task_id text check (calendar_task_id ~ '^T-[0-9]{4,}$'),
    library_ref      uuid references library_files(id) on delete set null,
    comment          text,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now()
);

create index if not exists work_items_status_idx
    on work_items (status, created_at desc);
create index if not exists work_items_planned_idx
    on work_items (planned_date, planned_hour) where planned_date is not null;

comment on table work_items is
    'единица контента v2: заявка агента → утверждение → план → публикация';
