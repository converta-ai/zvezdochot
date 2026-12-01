"""Проекты — карточки из канона (Projects/*/BRIEF.md, canon.py), не из формы.

Запись в базе нужна ради связей: ветки, файлы библиотеки, очередь утверждения
и память ссылаются на projects.id. Поля карточки — из YAML-шапки брифа;
описание — первый абзац «## 1. Зачем проект». Узел карты целей — ссылка в
calendar/goals.yml, а не копия. Ручного редактирования карточек нет: правится
канон, потом pull (или кнопка «Обновить из канона»).
"""
from __future__ import annotations

from . import context, db

_FIELDS = """p.id, p.name, p.description, p.node, p.stage, p.created_at, p.archived_at,
             p.source, p.canon_key, p.folder, p.domain, p.owner, p.lead_agent, p.goal_link,
             p.status_text, p.readiness, p.next_gate, p.canon_updated, p.files_count,
             p.synced_at"""


async def catalogue() -> list[dict]:
    """Живые карточки: без superseded_by_canon. «N файлов» — файлы папки в
    клоне канона (files_count), веток — по базе."""
    rows = await db.fetch(
        f"""select {_FIELDS},
                   (select count(*) from chats c where c.project_id = p.id) as chats
            from projects p
            where p.superseded_at is null and p.archived_at is null
            order by lower(p.name)"""
    )
    nodes = (context.goals_map().get("nodes") or {})
    out = []
    for r in rows:
        item = dict(r)
        item["id"] = str(item["id"])
        item["files"] = item["files_count"]
        node = nodes.get(item["node"]) if item["node"] else None
        item["node_title"] = node.get("title") if node else None
        if item.get("synced_at"):
            item["synced_at"] = item["synced_at"].isoformat()
        out.append(item)
    return out


async def get(project_id: str) -> dict | None:
    row = await db.fetchrow(
        f"""select {_FIELDS}, p.instructions from projects p where p.id = $1""", project_id
    )
    if row is None:
        return None
    item = dict(row)
    item["id"] = str(item["id"])
    return item


async def files(project_id: str, limit: int = 50) -> list[dict]:
    """Файлы проекта: и загруженные в него, и пришедшие из его веток."""
    rows = await db.fetch(
        """select f.id, f.title, f.category, f.size_bytes, f.created_at
           from library_files f
           left join chats c on c.id = f.chat_id
           where f.deleted_at is null
             and (f.project_id = $1 or c.project_id = $1)
           order by f.created_at desc
           limit $2""",
        project_id, limit,
    )
    return [dict(r) | {"id": str(r["id"])} for r in rows]
