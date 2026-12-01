-- 009 — слоты моделей (дельта 6 постановки 27–28.08.2026).
--
-- В чате владелец видит ярлыки «Топ_1 / Топ_2 / Рабочая_1 / Рабочая_2 / Кодер»,
-- а не имена моделей. Соответствие слот → алиас LiteLLM настраивается на
-- экране «Мои агенты»; каждое изменение поднимает version. В каждом вызове
-- журнал (call_journal) хранит слот, версию слота на момент вызова и
-- фактическую модель — по записи всегда видно, «какая модель тогда стояла
-- за ярлыком». Начальные соответствия — из действующих алиасов config.yaml,
-- меняются админом в один клик.

create table if not exists model_slots (
    slot       text primary key
               check (slot in ('top1', 'top2', 'work1', 'work2', 'coder')),
    title      text not null,
    model      text not null,          -- алиас LiteLLM
    version    integer not null default 1,
    updated_at timestamptz not null default now()
);

insert into model_slots (slot, title, model) values
    ('top1',  'Топ_1',     'brain-claude'),
    ('top2',  'Топ_2',     'brain-gpt'),
    ('work1', 'Рабочая_1', 'brain-deepseek'),
    ('work2', 'Рабочая_2', 'brain-deepseek-reasoner'),
    ('coder', 'Кодер',     'code')
on conflict (slot) do nothing;

alter table call_journal add column if not exists slot text;
alter table call_journal add column if not exists slot_version integer;
