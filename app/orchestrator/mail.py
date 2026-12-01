"""Входящая почта: приём письма и лента для экрана «Почта».

Вход тот же, что у `/notify`, и по той же причине: заголовок Access край
Cloudflare ставит только на запросы через туннель, а письма приносит Worker
снаружи. Поэтому `POST /inbox` закрыт `notify_token`, а не Access.

Тело письма в базе не хранится — оно кладётся в библиотеку обычной карточкой
(`source='mail'`), в строке `inbox` остаётся только `body_ref`. Причина та же,
по которой файлы из чатов идут через библиотеку: второй склад файлов пришлось
бы потом сводить с первым.

Классификации при приёме нет: `kind` остаётся пустым, пока за письма не
возьмётся агент. Уведомления по почте тоже не шлются — будить владельца на каждый
сервисный автоответ хуже, чем не будить вовсе. И то, и другое включается
отдельным решением.
"""
from __future__ import annotations

import logging
from datetime import datetime

from . import db, library

log = logging.getLogger("orchestrator.mail")

KINDS = ("lead", "client", "partner", "service", "spam")
STATUSES = ("new", "read", "routed", "archived")


async def _one_chunk(text: str):
    yield text.encode("utf-8")


def _row(r) -> dict:
    d = dict(r)
    d["id"] = str(d["id"])
    return d


async def receive(*, domain: str, to_addr: str, from_addr: str,
                  subject: str | None = None, body: str | None = None,
                  received_at: datetime | None = None) -> dict:
    """Письмо → карточка библиотеки с телом → строка inbox со ссылкой на неё."""
    body_ref = None
    if body:
        title = (subject or "письмо").strip()[:120] or "письмо"
        card = await library.save_stream(_one_chunk(body), filename=f"{title}.txt",
                                         mime="text/plain", source="mail")
        body_ref = card["id"]

    row = await db.fetchrow(
        """insert into inbox (domain, to_addr, from_addr, subject, body_ref, received_at)
           values ($1, $2, $3, $4, $5, coalesce($6, now()))
           returning id, domain, to_addr, from_addr, subject, received_at,
                     kind, body_ref, status, created_at""",
        domain, to_addr, from_addr, subject, body_ref, received_at,
    )
    log.info("почта: принято письмо для %s от %s (%s)", to_addr, from_addr,
             "с телом" if body_ref else "без тела")
    return _row(row)


async def listing(status: str | None = None, kind: str | None = None,
                  limit: int = 100) -> list[dict]:
    rows = await db.fetch(
        """select id, domain, to_addr, from_addr, subject, received_at,
                  kind, body_ref, status, created_at
             from inbox
            where ($1::text is null or status = $1)
              and ($2::text is null or kind = $2)
            order by received_at desc
            limit $3""",
        status, kind, limit,
    )
    return [_row(r) for r in rows]


async def get(inbox_id: str) -> dict | None:
    """Входящее целиком: шапка и тело из карточки библиотеки (текст как пришёл)."""
    row = await db.fetchrow(
        """select id, domain, to_addr, from_addr, subject, received_at,
                  kind, body_ref, status, created_at
             from inbox where id = $1::uuid""",
        inbox_id,
    )
    if row is None:
        return None
    d = _row(row)
    d["body"] = None
    if d.get("body_ref"):
        card = await library.get(d["body_ref"])
        if card:
            try:
                from pathlib import Path
                d["body"] = Path(card["path"]).read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                d["body_error"] = f"тело не прочиталось: {exc.strerror or exc}"
    return d


async def counts() -> dict[str, int]:
    rows = await db.fetch("select status, count(*) as n from inbox group by status")
    out = {s: 0 for s in STATUSES}
    for r in rows:
        out[r["status"]] = r["n"]
    return out


async def set_status(inbox_id: str, status: str) -> dict | None:
    if status not in STATUSES:
        raise ValueError(f"статус письма — одно из {', '.join(STATUSES)}")
    row = await db.fetchrow(
        """update inbox set status = $2 where id = $1
           returning id, domain, to_addr, from_addr, subject, received_at,
                     kind, body_ref, status, created_at""",
        inbox_id, status,
    )
    return _row(row) if row else None


async def set_kind(inbox_id: str, kind: str) -> dict | None:
    if kind not in KINDS:
        raise ValueError(f"тип письма — одно из {', '.join(KINDS)}")
    row = await db.fetchrow(
        """update inbox set kind = $2 where id = $1
           returning id, domain, to_addr, from_addr, subject, received_at,
                     kind, body_ref, status, created_at""",
        inbox_id, kind,
    )
    return _row(row) if row else None
