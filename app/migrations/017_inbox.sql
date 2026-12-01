-- 017 — inbox: входящая почта под почтовый контур (Email Routing + Worker →
-- /inbox — следующий этап). Сейчас только таблица: письмо → классификация →
-- статус. body_ref — ссылка на тело (карточка библиотеки или объект R2),
-- само тело в базе не хранится.

create table if not exists inbox (
    id          uuid primary key default gen_random_uuid(),
    domain      text not null,
    to_addr     text not null,
    from_addr   text not null,
    subject     text,
    received_at timestamptz not null default now(),
    kind        text check (kind in ('lead', 'client', 'partner', 'service', 'spam')),
    body_ref    text,
    status      text not null default 'new'
                check (status in ('new', 'read', 'routed', 'archived')),
    created_at  timestamptz not null default now()
);

create index if not exists inbox_status_idx on inbox (status, received_at desc);
create index if not exists inbox_domain_idx on inbox (domain, received_at desc);
