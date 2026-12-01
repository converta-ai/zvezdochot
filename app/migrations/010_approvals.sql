-- 010 — утверждение материалов (экран F, модуль 6 концепции).
--
-- Очередь наполняется без выдумок: файл, который агент принёс через outbox,
-- попадает в библиотеку и одновременно встаёт сюда карточкой на решение.
-- Тип выводится из категории файла (doc → текст, img → изображение,
-- vid/aud → кадры); «тема» появится, когда появится её источник.
-- Комментарии — отдельной таблицей: их может быть несколько, и они
-- переживают смену статуса.

create table if not exists approvals (
    id          uuid primary key default gen_random_uuid(),
    kind        text not null check (kind in ('topic', 'article', 'image', 'frame')),
    title       text not null,
    agent       text not null,
    file_id     uuid references library_files(id) on delete set null,
    chat_id     uuid references chats(id) on delete set null,
    project_id  uuid references projects(id) on delete set null,
    status      text not null default 'pending'
                check (status in ('pending', 'approved', 'rejected', 'revision')),
    resolution  text,
    created_at  timestamptz not null default now(),
    decided_at  timestamptz
);

create index if not exists approvals_pending_idx
    on approvals (created_at desc) where status = 'pending';

create table if not exists approval_comments (
    id          bigint generated always as identity primary key,
    approval_id uuid not null references approvals(id) on delete cascade,
    author      text not null,          -- 'max' или id агента
    body        text not null,
    created_at  timestamptz not null default now()
);

create index if not exists approval_comments_appr_idx
    on approval_comments (approval_id, created_at);
