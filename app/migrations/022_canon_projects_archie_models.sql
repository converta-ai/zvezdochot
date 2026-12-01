-- 022 — экраны «Проекты» и «Мои агенты» из канона, модели только
-- у Арчи (конверт владельца 07.09.2026).
--
-- projects: карточка собирается из Projects/<имя>/BRIEF.md канона (CANON_DIR):
-- YAML-шапка с полем project: + первый абзац «## 1. Зачем проект». Своих карточек
-- приложение больше не заводит. Старые записи (в т.ч. SocSeti) не удаляются —
-- получают superseded_at («superseded_by_canon») и уходят из выдачи; их ветки
-- перепривязываются по совпадению имени (делает canon.sync на старте). Уникальность
-- имени — только среди живых записей: старая карточка проекта лежит рядом
-- с канонической, но в выдачу не попадает.
--
-- archie_models: позиции моделей Арчи вместо общего экрана «Слоты моделей»:
--   primary  — модель Claude Code по подписке Max (fable | opus | sonnet),
--              значение уходит в `claude -p --model`;
--   alt      — одна модель шлюза LiteLLM из живого /model/info, включается явно
--              (enabled): тогда Claude Code ходит в LiteLLM (ANTHROPIC_BASE_URL,
--              ключ vkey_orchestrator), расход виден в SpendLogs тегом orchestrator;
--   fallback — резерв моста при исчерпании лимита подписки (было FALLBACK_MODEL
--              в config.py, теперь меняется с панели);
--   gen_image / gen_video / gen_audio — генераторные модели для пайплайнов медиа,
--              пустое значение — честное «не назначено».
-- Журнал вызовов сохраняется: call_journal.slot — позиция, slot_version — её
-- версия, model — фактическая модель. Генераторные значения и их версии
-- переносятся из model_slots. Таблица model_slots не удаляется — помечена
-- устаревшей, код её больше не читает.
--
-- chats: ветки «Димон и бригада» (agent = 'hermes', профиль default Hermes)
-- переводятся на бота hermes-dimon; сессии Hermes живут в профиле, поэтому
-- старый agent_session_id сбрасывается — ветка продолжается с историей блоком.

alter table projects add column if not exists source        text not null default 'app';
alter table projects add column if not exists canon_key     text;
alter table projects add column if not exists folder        text;
alter table projects add column if not exists domain        text;
alter table projects add column if not exists owner         text;
alter table projects add column if not exists lead_agent    text;
alter table projects add column if not exists goal_link     text;
alter table projects add column if not exists status_text   text;
alter table projects add column if not exists readiness     text;
alter table projects add column if not exists next_gate     text;
alter table projects add column if not exists canon_updated text;
alter table projects add column if not exists files_count   integer not null default 0;
alter table projects add column if not exists superseded_at timestamptz;
alter table projects add column if not exists synced_at     timestamptz;
alter table projects drop constraint if exists projects_source_check;
alter table projects add constraint projects_source_check check (source in ('app', 'canon'));

alter table projects drop constraint if exists projects_name_key;
create unique index if not exists projects_name_live_idx
    on projects (name) where superseded_at is null;
create unique index if not exists projects_canon_key_idx
    on projects (canon_key) where canon_key is not null;

comment on column projects.superseded_at is
    'superseded_by_canon: запись вытеснена карточкой из канона (или исчезла из него) — из выдачи убрана, ветки перепривязаны, сама запись хранится';
comment on column projects.canon_key is 'поле project: из YAML-шапки BRIEF.md канона';

create table if not exists canon_sync (
    id        boolean primary key default true check (id),   -- ровно одна строка
    head      text,                                          -- коммит канона, из которого собраны карточки
    synced_at timestamptz,
    projects  integer not null default 0,
    agents    integer not null default 0,
    error     text
);
insert into canon_sync (id) values (true) on conflict (id) do nothing;

create table if not exists archie_models (
    position   text primary key
               check (position in ('primary', 'alt', 'fallback',
                                   'gen_image', 'gen_video', 'gen_audio')),
    title      text not null,
    value      text,
    enabled    boolean not null default true,
    version    integer not null default 1,
    updated_at timestamptz not null default now()
);

-- primary = fable: так мост работает сейчас (settings.json Claude Code на хосте —
-- claude-fable-5-1); fallback = brain-deepseek (FALLBACK_MODEL config.py с 07.09).
insert into archie_models (position, title, value, enabled) values
    ('primary',  'Основная — Claude Code по подписке', 'fable',          true),
    ('alt',      'Альтернатива — через шлюз LiteLLM',  null,             false),
    ('fallback', 'Резерв моста чата',                  'brain-deepseek', true)
on conflict (position) do nothing;

-- Генераторные позиции — перенос из слотов вместе с версией (журнал остаётся читаемым).
insert into archie_models (position, title, value, enabled, version)
select 'gen_image', 'Картинки', s.model, true, s.version from model_slots s where s.slot = 'gen_image'
union all
select 'gen_video', 'Видео',    s.model, true, s.version from model_slots s where s.slot = 'gen_video'
union all
select 'gen_audio', 'Озвучка',  s.model, true, s.version from model_slots s where s.slot = 'gen_audio'
on conflict (position) do nothing;
insert into archie_models (position, title, value) values
    ('gen_image', 'Картинки', null),
    ('gen_video', 'Видео',    null),
    ('gen_audio', 'Озвучка',  null)
on conflict (position) do nothing;

comment on table model_slots is
    'устарела 07.09.2026: общие слоты заменены позициями моделей Арчи (archie_models); код не читает; не удалять без владельца';

update chats set agent = 'hermes-dimon', agent_session_id = null where agent = 'hermes';
update chats set participants = array_replace(participants, 'hermes', 'hermes-dimon')
 where 'hermes' = any(participants);
