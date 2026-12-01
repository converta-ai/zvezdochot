-- 012 — память проекта (Пакет 2 п.B: предложение Арчи + две правки владельца).
--
-- instructions — начальные инструкции проекта; по правке владельца поле
-- заполняется ПРИ СОЗДАНИИ проекта, а не только правится потом.
-- stage — этап проекта. Он входит в блок ПРОЕКТ («цели, ЭТАП, вехи, алгоритм,
-- инструкции, что где лежит») и станет источником значения по умолчанию для
-- «План / Выполнение» (постановка 28.08: ветка проекта на этапе планирования
-- открывается в «Плане»). Существующие проекты получают stage='planning' —
-- честное значение: этап им никто ещё не выставлял.
-- Блок ПРОЕКТ уходит каждому агенту при каждом обмене — это код (context.py),
-- не схема.

alter table projects add column if not exists instructions text not null default '';
alter table projects add column if not exists stage text not null default 'planning';

alter table projects add constraint projects_stage_check
    check (stage in ('planning', 'production', 'paused', 'done'));

comment on column projects.instructions is
    'начальные инструкции проекта; задаются при создании (Пакет 2 п.B), уходят агентам в блоке ПРОЕКТ при каждом обмене';
comment on column projects.stage is
    'этап проекта: planning | production | paused | done; источник default для режима «План / Выполнение»';
