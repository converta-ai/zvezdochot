-- 005 — проекты и библиотека файлов.
--
-- Проекты нужны уже на экране чата: «+» рядом с «Недавние чаты» заводит ветку
-- не только с агентом, но и с проектом, и Оркестратор получает в контексте
-- описание проекта и список его файлов. Сам экран «Проекты» приезжает отдельно.
--
-- Библиотека нужна там же: прикреплённый в чате файл обязан попасть в библиотеку,
-- а не осесть во временном каталоге. Файл лежит на диске сервера
-- (LIBRARY_DIR/<категория>/), в базе — только карточка и путь.
-- Перенос в R2 меняет library.py, а не эту таблицу.

create table if not exists projects (
    id          uuid primary key default gen_random_uuid(),
    name        text not null unique,
    description text not null default '',
    node        text,                    -- узел карты целей из calendar/goals.yml
    created_at  timestamptz not null default now(),
    archived_at timestamptz
);

comment on column projects.node is
    'идентификатор узла из calendar/goals.yml; проверяется приложением, а не базой —
     источник правды по узлам остаётся файлом, а не копией в базе';

-- Стартовые демо-проекты. Узлы — узлы демо-карты целей (calendar/demo_seed.py).
insert into projects (name, description, node) values
  ('Demo Product',
   'Демо-проект: продукт, который команда агентов помогает запустить.',
   'product'),
  ('Max Squad',
   'Само приложение: экраны, агенты, календарь и цели, утверждение материалов.',
   'ops')
on conflict (name) do nothing;

-- ------------------------------------------------------------- библиотека

create table if not exists library_files (
    id          uuid primary key default gen_random_uuid(),
    category    text not null check (category in ('doc', 'img', 'vid', 'aud')),
    title       text not null,            -- имя, как его дал человек
    stored_name text not null,            -- имя на диске, без пользовательских символов
    mime        text not null default '',
    size_bytes  bigint not null check (size_bytes >= 0),
    source      text not null default 'upload' check (source in ('upload', 'chat', 'agent')),
    chat_id     uuid references chats(id) on delete set null,
    project_id  uuid references projects(id) on delete set null,
    created_at  timestamptz not null default now(),
    deleted_at  timestamptz
);

create index if not exists library_files_cat_idx
    on library_files (category, created_at desc) where deleted_at is null;
create index if not exists library_files_chat_idx
    on library_files (chat_id) where deleted_at is null;

-- Вложения сообщения: один файл может быть прикреплён к нескольким сообщениям
-- и при этом остаётся одной карточкой в библиотеке.
create table if not exists message_files (
    message_id bigint not null references messages(id) on delete cascade,
    file_id    uuid   not null references library_files(id) on delete cascade,
    primary key (message_id, file_id)
);

-- ------------------------------------------------------- ветка по проекту

alter table chats add column if not exists project_id uuid references projects(id) on delete set null;
create index if not exists chats_project_idx on chats (project_id);
