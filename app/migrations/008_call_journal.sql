-- 008 — журнал обменов (дельта 5 порядка 27.08.2026).
--
-- Зачем: model_calls — учётная таблица, строка появляется только ПОСЛЕ обмена.
-- Если API перезапущен посреди вызова, следа нет вообще, а placeholder ответа
-- висит в status='thinking' навсегда. Журнал пишется ДО запуска (running)
-- и финализируется после (ok | error); recovery-проход на старте API закрывает
-- зависшие running как interrupted (это не error: обмен прерван перезапуском).
-- 'unknown' — на случай финализации, исход которой установить нельзя.
--
-- Отдельная малая таблица, а не расширение model_calls: у учёта и у
-- операционного журнала разные жизненные циклы и потребители; model_calls
-- не трогаем.

create table if not exists call_journal (
    id          bigint generated always as identity primary key,
    started_at  timestamptz not null default now(),
    finished_at timestamptz,
    status      text not null default 'running'
                check (status in ('running', 'ok', 'error', 'interrupted', 'unknown')),
    caller      text not null,                    -- orchestrator | id агента
    route       text check (route in ('claude-code', 'litellm', 'agent')),
    model       text,                             -- заявленная; после финализации — фактическая
    chat_id     uuid references chats(id) on delete set null,
    message_id  bigint references messages(id) on delete set null,  -- placeholder ответа
    duration_ms integer,
    error       text
);

create index if not exists call_journal_running_idx on call_journal (status) where status = 'running';
create index if not exists call_journal_started_idx on call_journal (started_at desc);

-- Прерванный обмен — честное состояние сообщения, а не 'error':
-- interrupted можно повторить кнопкой, error — осознанный отказ.
alter table messages drop constraint if exists messages_status_check;
alter table messages add constraint messages_status_check
    check (status in ('thinking', 'done', 'error', 'interrupted'));
