-- 018 — вьюхи табло: agent_leaderboard и prompt_version_stats.
--
-- agent_leaderboard: по каждому активному агенту — сумма звёзд, средняя,
-- число закрытых задач, средняя за 30 дней и текущая серия оценок ≥ 4
-- (считается от последней оценки назад, обрывается на первой < 4).
-- prompt_version_stats: то же в разрезе версии промта — какая версия
-- собирает больше звёзд.

create or replace view agent_leaderboard as
with rated as (
    select s.agent_id, s.stars, s.created_at,
           row_number() over (partition by s.agent_id order by s.created_at desc, s.id desc) as rn
    from stars s
),
streak as (
    -- длина префикса «все ≥ 4» в ряду оценок от новых к старым
    select agent_id, count(*) as current_streak
    from (
        select agent_id, rn,
               bool_and(stars >= 4) over (partition by agent_id order by rn
                                         rows between unbounded preceding and current row) as all_ok
        from rated
    ) t
    where all_ok
    group by agent_id
),
done as (
    select agent_id, count(*) as tasks_count
    from tasks where status = 'done'
    group by agent_id
)
select a.id as agent_id,
       a.name,
       a.wrapper,
       a.role,
       coalesce(sum(r.stars), 0)::int                              as total,
       round(avg(r.stars), 2)                                      as avg,
       coalesce(d.tasks_count, 0)::int                             as tasks_count,
       count(r.stars)::int                                         as rated_count,
       round(avg(r.stars) filter (where r.created_at >= now() - interval '30 days'), 2)
                                                                   as avg_30d,
       coalesce(st.current_streak, 0)::int                         as current_streak
from agents a
left join rated  r  on r.agent_id  = a.id
left join done   d  on d.agent_id  = a.id
left join streak st on st.agent_id = a.id
where a.active
group by a.id, a.name, a.wrapper, a.role, d.tasks_count, st.current_streak
order by avg desc nulls last, total desc, a.id;

create or replace view prompt_version_stats as
select pv.id                                   as prompt_version_id,
       pv.agent_id,
       pv.version,
       pv.status,
       count(distinct t.id)::int               as tasks_count,
       count(s.id)::int                        as rated_count,
       coalesce(sum(s.stars), 0)::int          as total,
       round(avg(s.stars), 2)                  as avg,
       max(t.finished_at)                      as last_finished_at
from prompt_versions pv
left join tasks t on t.prompt_version_id = pv.id
left join stars s on s.task_id = t.id
group by pv.id, pv.agent_id, pv.version, pv.status
order by pv.agent_id, pv.version;
