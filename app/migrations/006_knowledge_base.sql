-- 006 — память агентов (knowledge_base) и сессии агентов в ветках.
--
-- Пункт A постановки от 27.08.2026: база знаний pgvector + Voyage, агенты
-- пишут и читают память. Схема — по docs/architecture.md: voyage-4-large,
-- 1024 измерения, halfvec, гибридный поиск (вектор + tsvector, RRF, реранк).
-- Эмбеддинг считает приложение через алиас `embed`; агент напрямую в таблицу
-- не пишет — только через Оркестратор, поэтому и ключ здесь оркестраторский.

-- Сессия агента в ветке (hermes --resume, opencode --session). Текст, а не uuid:
-- формат идентификатора у каждого агента свой.
alter table chats add column if not exists agent_session_id text;

create extension if not exists vector;

create table if not exists knowledge_base (
    id               bigint generated always as identity primary key,
    agent            text not null,        -- id собеседника из agents.py
    memory_type      text not null default 'episodic'
                     check (memory_type in ('episodic', 'decision', 'summary')),
    body             text not null,
    chunk_hash       text not null,        -- sha256 нормализованного текста, для дедупа
    embedding        halfvec(1024),
    embedding_model  text not null default 'voyage-4-large',
    dims             int  not null default 1024,
    embedded_at      timestamptz,
    -- русский + simple: имена, артикулы и латиница не должны теряться при поиске
    tsv              tsvector generated always as
                     (to_tsvector('russian', body) || to_tsvector('simple', body)) stored,
    data_class       text not null default 'internal'
                     check (data_class in ('public', 'internal', 'pii')),
    chat_id          uuid references chats(id) on delete set null,
    project_id       uuid references projects(id) on delete set null,
    last_accessed_at timestamptz,
    access_count     int not null default 0,
    expires_at       timestamptz,          -- эпизоды протухают, decision — нет (null)
    created_at       timestamptz not null default now(),
    unique (agent, chunk_hash)
);

create index if not exists knowledge_base_embedding_idx
    on knowledge_base using hnsw (embedding halfvec_cosine_ops);
create index if not exists knowledge_base_tsv_idx
    on knowledge_base using gin (tsv);
create index if not exists knowledge_base_agent_idx
    on knowledge_base (agent, created_at desc);
