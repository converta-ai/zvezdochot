-- 016 — реестр агентов, версии промтов, задачи, звёзды, эталоны
-- (этап 1, шаг 5). docs/architecture.md предусматривал `agents` и `tasks`.
--
-- agents          — реестр собеседников и ботов (hermes-dimon, …); wrapper —
--                   обёртка (claude-code | hermes | dsh), role — роль по профилю.
-- prompt_versions — id = путь в prompts/ репозитория (prompts/hermes/dimon/v1.md).
-- tasks           — единица работы агента: конверт ушёл → отчёт пришёл.
-- stars           — оценка владельца за задачу (1–5); одна оценка на задачу от одного
--                   оценщика, повторная — замена (upsert в API).
-- exemplars       — эталоны: материал из библиотеки, признанный образцом для роли.

create table if not exists agents (
    id          text primary key,
    name        text not null,
    wrapper     text not null check (wrapper in ('claude-code', 'hermes', 'dsh')),
    role        text not null,
    active      boolean not null default true,
    created_at  timestamptz not null default now()
);

create table if not exists prompt_versions (
    id          text primary key,             -- путь в prompts/, напр. prompts/hermes/dimon/v1.md
    agent_id    text not null references agents(id) on delete cascade,
    version     text not null,                -- v1, v2 …
    status      text not null default 'draft'
                check (status in ('draft', 'active', 'retired-pending', 'retired')),
    created_at  timestamptz not null default now(),
    unique (agent_id, version)
);

create table if not exists tasks (
    id                uuid primary key default gen_random_uuid(),
    agent_id          text not null references agents(id),
    prompt_version_id text references prompt_versions(id) on delete set null,
    calendar_task_id  text check (calendar_task_id ~ '^T-[0-9]{4,}$'),
    title             text not null,
    report_text       text,
    status            text not null default 'new'
                      check (status in ('new', 'running', 'done', 'failed')),
    created_at        timestamptz not null default now(),
    finished_at       timestamptz
);

create index if not exists tasks_agent_idx on tasks (agent_id, created_at desc);

create table if not exists stars (
    id          bigint generated always as identity primary key,
    task_id     uuid not null references tasks(id) on delete cascade,
    agent_id    text not null references agents(id),
    stars       smallint not null check (stars between 1 and 5),
    given_by    text not null,
    comment     text,
    created_at  timestamptz not null default now(),
    unique (task_id, given_by)
);

create index if not exists stars_agent_idx on stars (agent_id, created_at desc);

create table if not exists exemplars (
    id                bigint generated always as identity primary key,
    library_ref       uuid references library_files(id) on delete set null,
    role              text not null,
    prompt_version_id text references prompt_versions(id) on delete set null,
    stars             smallint check (stars between 1 and 5),
    why               text,
    set_by            text not null,
    active            boolean not null default true,
    created_at        timestamptz not null default now()
);

create index if not exists exemplars_role_idx on exemplars (role) where active;

-- Три живых собеседника v1. Боты Hermes появятся шагом 6 после «утверждаю».
insert into agents (id, name, wrapper, role) values
    ('orchestrator', 'Арчи',            'claude-code', 'оркестратор'),
    ('hermes',       'Димон и бригада', 'hermes',      'бригадир'),
    ('dsh',          'Harness',         'dsh',         'стенд моделей')
on conflict (id) do nothing;
