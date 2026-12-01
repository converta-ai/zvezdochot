"""Модель данных v2 (этап 1 «Фундамент», шаг 5): work_items, tasks, stars,
exemplars, табло. Только данные и API — экраны утверждаются отдельно.

Правило прежнее: ничего не выдумывается. Пустой список — честное пустое
состояние; статус меняется только на допустимый; звёзды — только за
существующую задачу и только 1–5.
"""
from __future__ import annotations

import logging

from . import db

log = logging.getLogger("orchestrator.work")

WORK_KINDS = ("article", "post", "video", "page", "report", "other")
WORK_STATUSES = ("draft", "pending_approval", "approved", "rejected",
                 "scheduled", "published")
TASK_STATUSES = ("new", "running", "done", "failed")


def _row(r) -> dict:
    d = dict(r)
    for k in ("id", "library_ref", "task_id"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    return d


# ------------------------------------------------------------------ work_items

async def create_work_item(*, project: str | None, agent_source: str, kind: str,
                           title: str, planned_date=None, planned_hour: int | None = None,
                           calendar_task_id: str | None = None, library_ref: str | None = None,
                           comment: str | None = None, status: str = "draft") -> dict:
    if kind not in WORK_KINDS:
        raise ValueError(f"kind должен быть одним из: {', '.join(WORK_KINDS)}")
    if status not in WORK_STATUSES:
        raise ValueError(f"status должен быть одним из: {', '.join(WORK_STATUSES)}")
    if library_ref is not None:
        exists = await db.fetchrow("select id from library_files where id = $1::uuid "
                                   "and deleted_at is null", library_ref)
        if exists is None:
            raise ValueError("library_ref: такой карточки в библиотеке нет")
    row = await db.fetchrow(
        """insert into work_items (project, agent_source, kind, status, title,
                                   planned_date, planned_hour, calendar_task_id,
                                   library_ref, comment)
           values ($1, $2, $3, $4, $5, $6, $7, $8, $9::uuid, $10)
           returning *""",
        project, agent_source, kind, status, title, planned_date, planned_hour,
        calendar_task_id, library_ref, comment,
    )
    return _row(row)


async def list_work_items(status: str | None, limit: int = 100) -> list[dict]:
    if status is not None and status not in WORK_STATUSES:
        raise ValueError(f"status должен быть одним из: {', '.join(WORK_STATUSES)}")
    rows = await db.fetch(
        """select w.*, f.title as library_title
           from work_items w
           left join library_files f on f.id = w.library_ref
           where ($1::text is null or w.status = $1)
           order by w.planned_date nulls last, w.planned_hour nulls last, w.created_at desc
           limit $2""",
        status, limit,
    )
    return [_row(r) for r in rows]


async def set_work_item_status(item_id: str, status: str, comment: str | None) -> dict | None:
    if status not in WORK_STATUSES:
        raise ValueError(f"status должен быть одним из: {', '.join(WORK_STATUSES)}")
    row = await db.fetchrow(
        """update work_items
           set status = $2, comment = coalesce($3, comment), updated_at = now()
           where id = $1::uuid
           returning *""",
        item_id, status, comment,
    )
    return _row(row) if row else None


# ----------------------------------------------------------------------- tasks

async def create_task(*, agent_id: str, title: str, prompt_version_id: str | None = None,
                      calendar_task_id: str | None = None, status: str = "new",
                      report_text: str | None = None) -> dict:
    if status not in TASK_STATUSES:
        raise ValueError(f"status должен быть одним из: {', '.join(TASK_STATUSES)}")
    agent = await db.fetchrow("select id from agents where id = $1", agent_id)
    if agent is None:
        raise ValueError(f"агента «{agent_id}» нет в реестре agents")
    if prompt_version_id is not None:
        pv = await db.fetchrow("select id from prompt_versions where id = $1", prompt_version_id)
        if pv is None:
            raise ValueError("prompt_version_id: такой версии промта нет")
    row = await db.fetchrow(
        """insert into tasks (agent_id, prompt_version_id, calendar_task_id, title,
                              report_text, status, finished_at)
           values ($1, $2, $3, $4, $5, $6,
                   case when $6 in ('done', 'failed') then now() end)
           returning *""",
        agent_id, prompt_version_id, calendar_task_id, title, report_text, status,
    )
    return _row(row)


async def finish_task(task_id: str, status: str, report_text: str | None) -> dict | None:
    if status not in TASK_STATUSES:
        raise ValueError(f"status должен быть одним из: {', '.join(TASK_STATUSES)}")
    row = await db.fetchrow(
        """update tasks
           set status = $2, report_text = coalesce($3, report_text),
               finished_at = case when $2 in ('done', 'failed') then now() else finished_at end
           where id = $1::uuid
           returning *""",
        task_id, status, report_text,
    )
    return _row(row) if row else None


async def list_tasks(agent_id: str | None, limit: int = 100) -> list[dict]:
    rows = await db.fetch(
        """select t.*, s.stars, s.given_by as stars_by
           from tasks t
           left join stars s on s.task_id = t.id
           where ($1::text is null or t.agent_id = $1)
           order by t.created_at desc limit $2""",
        agent_id, limit,
    )
    return [_row(r) for r in rows]


# ----------------------------------------------------------------------- stars

async def give_stars(task_id: str, stars: int, given_by: str, comment: str | None) -> dict:
    if not 1 <= stars <= 5:
        raise ValueError("stars — целое от 1 до 5")
    task = await db.fetchrow("select id, agent_id from tasks where id = $1::uuid", task_id)
    if task is None:
        raise LookupError("задачи с таким id нет")
    row = await db.fetchrow(
        """insert into stars (task_id, agent_id, stars, given_by, comment)
           values ($1::uuid, $2, $3, $4, $5)
           on conflict (task_id, given_by) do update
               set stars = excluded.stars, comment = excluded.comment, created_at = now()
           returning *""",
        task_id, task["agent_id"], stars, given_by, comment,
    )
    return _row(row)


async def leaderboard() -> list[dict]:
    rows = await db.fetch("select * from agent_leaderboard")
    out = []
    for r in rows:
        d = dict(r)
        for k in ("avg", "avg_30d"):
            d[k] = float(d[k]) if d[k] is not None else None
        out.append(d)
    return out


async def prompt_version_stats() -> list[dict]:
    rows = await db.fetch("select * from prompt_version_stats")
    out = []
    for r in rows:
        d = dict(r)
        d["avg"] = float(d["avg"]) if d["avg"] is not None else None
        out.append(d)
    return out


# ------------------------------------------------------------------- exemplars

async def create_exemplar(*, role: str, set_by: str, library_ref: str | None = None,
                          prompt_version_id: str | None = None, stars: int | None = None,
                          why: str | None = None) -> dict:
    if stars is not None and not 1 <= stars <= 5:
        raise ValueError("stars — целое от 1 до 5")
    if library_ref is None and prompt_version_id is None:
        raise ValueError("эталон должен указывать хотя бы на library_ref или prompt_version_id")
    if library_ref is not None:
        exists = await db.fetchrow("select id from library_files where id = $1::uuid "
                                   "and deleted_at is null", library_ref)
        if exists is None:
            raise ValueError("library_ref: такой карточки в библиотеке нет")
    if prompt_version_id is not None:
        pv = await db.fetchrow("select id from prompt_versions where id = $1", prompt_version_id)
        if pv is None:
            raise ValueError("prompt_version_id: такой версии промта нет")
    row = await db.fetchrow(
        """insert into exemplars (library_ref, role, prompt_version_id, stars, why, set_by)
           values ($1::uuid, $2, $3, $4, $5, $6) returning *""",
        library_ref, role, prompt_version_id, stars, why, set_by,
    )
    return _row(row)


async def list_exemplars(role: str | None) -> list[dict]:
    rows = await db.fetch(
        """select e.*, f.title as library_title
           from exemplars e left join library_files f on f.id = e.library_ref
           where e.active and ($1::text is null or e.role = $1)
           order by e.role, e.created_at desc""",
        role,
    )
    return [_row(r) for r in rows]
