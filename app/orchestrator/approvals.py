"""Утверждение материалов (экран F, модуль 6 концепции).

Карточка не выдумывается: файл, принесённый агентом через outbox, попадает
в библиотеку и одновременно встаёт в очередь на решение. Решение и
комментарии хранятся при карточке (approval_comments); доставка решения
обратно агенту — отдельная будущая дельта, и интерфейс об этом не врёт.
"""
from __future__ import annotations

import logging

from . import db

log = logging.getLogger("orchestrator.approvals")

KIND_BY_CATEGORY = {"doc": "article", "img": "image", "vid": "frame", "aud": "frame"}

RESOLUTION = {
    "approve":  ("approved", "Утверждено — ушло в работу"),
    "reject":   ("rejected", "Отклонено"),
    "revision": ("revision", "Возвращено на доработку"),
    "reopen":   ("pending",  None),
}


async def submit(file_id: str, title: str, category: str, agent_id: str,
                 chat_id: str | None, project_id: str | None) -> None:
    """Файл агента встал в очередь. Сбой очереди не должен ронять обмен."""
    try:
        await db.execute(
            """insert into approvals (kind, title, agent, file_id, chat_id, project_id)
               values ($1, $2, $3, $4, $5, $6)""",
            KIND_BY_CATEGORY.get(category, "article"), title, agent_id,
            file_id, chat_id, project_id,
        )
    except Exception as exc:
        log.error("материал %s не встал в очередь утверждения: %s", title, exc)


async def catalogue() -> list[dict]:
    rows = await db.fetch(
        """select a.id, a.kind, a.title, a.agent, a.status, a.resolution,
                  a.created_at, a.decided_at,
                  a.chat_id, a.project_id, p.name as project_name,
                  f.id as file_id, f.category as file_category,
                  f.title as file_title, f.size_bytes, f.deleted_at
           from approvals a
           left join library_files f on f.id = a.file_id
           left join projects p on p.id = a.project_id
           order by (a.status = 'pending') desc, a.created_at desc"""
    )
    items = [dict(r) for r in rows]
    if not items:
        return items
    comments = await db.fetch(
        """select approval_id, author, body, created_at from approval_comments
           where approval_id = any($1::uuid[]) order by created_at""",
        [i["id"] for i in items],
    )
    by_appr: dict = {}
    for c in comments:
        by_appr.setdefault(c["approval_id"], []).append(
            {"author": c["author"], "body": c["body"], "created_at": c["created_at"]})
    for i in items:
        i["comments"] = by_appr.get(i["id"], [])
        i["id"] = str(i["id"])
        i["chat_id"] = str(i["chat_id"]) if i["chat_id"] else None
        i["project_id"] = str(i["project_id"]) if i["project_id"] else None
        i["file_id"] = str(i["file_id"]) if i["file_id"] else None
        i["file_deleted"] = i.pop("deleted_at") is not None
    return items


async def decide(approval_id: str, action: str, comment: str | None) -> dict:
    if action not in RESOLUTION:
        raise ValueError(f"неизвестное решение «{action}»")
    status, resolution = RESOLUTION[action]
    if comment and comment.strip():
        await db.execute(
            """insert into approval_comments (approval_id, author, body)
               values ($1, 'max', $2)""",
            approval_id, comment.strip(),
        )
        if resolution:
            resolution += " · с комментарием"
    row = await db.fetchrow(
        """update approvals
           set status = $2, resolution = $3,
               decided_at = case when $2 = 'pending' then null else now() end
           where id = $1
           returning id, status, resolution""",
        approval_id, status, resolution,
    )
    if row is None:
        raise LookupError("такой карточки нет")
    return {"id": str(row["id"]), "status": row["status"], "resolution": row["resolution"]}


async def add_comment(approval_id: str, body: str) -> dict:
    body = body.strip()
    if not body:
        raise ValueError("пустой комментарий")
    row = await db.fetchrow(
        """insert into approval_comments (approval_id, author, body)
           values ($1, 'max', $2) returning id, created_at""",
        approval_id, body,
    )
    return {"id": row["id"], "created_at": row["created_at"]}
