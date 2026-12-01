"""Сервис уведомлений.

Одно событие — строка в notifications и сообщение в Telegram. Порядок важен:
сначала строка, потом очередь на отправку. Если Telegram лежит, событие
не теряется — оно уже в базе со статусом pending, и воркер добьёт его позже.
Токенов Telegram агент не знает: единственный вход — POST /notify.
"""
from __future__ import annotations

import asyncio
import logging

from . import db, telegram
from .config import TELEGRAM_MAX_ATTEMPTS
from .ratelimit import client as redis_client

log = logging.getLogger("orchestrator.notify")

QUEUE_KEY = "notify:queue"


async def create(source: str, kind: str, title: str,
                 body: str | None = None, link: str | None = None) -> dict:
    row = await db.fetchrow(
        """insert into notifications (source, kind, title, body, link)
           values ($1, $2, $3, $4, $5)
           returning id, source, kind, title, body, link, telegram_status, created_at""",
        source, kind, title, body, link,
    )
    await redis_client().rpush(QUEUE_KEY, str(row["id"]))
    log.info("уведомление %s от %s поставлено в очередь", row["id"], source)
    return dict(row)


async def _deliver(notification_id: int) -> None:
    row = await db.fetchrow(
        """select id, source, title, body, link, telegram_status
           from notifications where id = $1""",
        notification_id,
    )
    if row is None or row["telegram_status"] != "pending":
        return

    text = telegram.render(row["source"], row["title"], row["body"], row["link"])
    for attempt in range(1, TELEGRAM_MAX_ATTEMPTS + 1):
        try:
            message_id = await telegram.send(text)
        except telegram.TelegramRetry as exc:
            if attempt == TELEGRAM_MAX_ATTEMPTS:
                await _mark_failed(notification_id, f"исчерпаны попытки: {exc}")
                return
            log.warning("уведомление %s: попытка %s не прошла (%s)",
                        notification_id, attempt, exc)
            await asyncio.sleep(exc.retry_after)
        except telegram.TelegramFailed as exc:
            await _mark_failed(notification_id, str(exc))
            return
        else:
            await db.execute(
                """update notifications
                   set telegram_status = 'sent', telegram_message_id = $2, telegram_error = null
                   where id = $1""",
                notification_id, message_id,
            )
            log.info("уведомление %s доставлено, message_id=%s", notification_id, message_id)
            return


async def _mark_failed(notification_id: int, error: str) -> None:
    await db.execute(
        "update notifications set telegram_status = 'failed', telegram_error = $2 where id = $1",
        notification_id, error[:500],
    )
    log.error("уведомление %s не доставлено: %s", notification_id, error)


async def worker() -> None:
    """Разбирает очередь. Живёт всё время работы сервиса."""
    r = redis_client()
    log.info("воркер уведомлений запущен")
    await requeue_pending()
    while True:
        try:
            item = await r.blpop(QUEUE_KEY, timeout=5)
            if item is None:
                continue
            await _deliver(int(item[1]))
        except asyncio.CancelledError:
            log.info("воркер уведомлений остановлен")
            raise
        except Exception:
            log.exception("воркер уведомлений: сбой, продолжаю")
            await asyncio.sleep(2)


async def requeue_pending() -> int:
    """После перезапуска сервиса возвращает в очередь всё, что зависло в pending."""
    rows = await db.fetch(
        "select id from notifications where telegram_status = 'pending' order by id"
    )
    if rows:
        await redis_client().rpush(QUEUE_KEY, *[str(r["id"]) for r in rows])
        log.info("возвращено в очередь: %s", len(rows))
    return len(rows)


async def feed(limit: int = 50, reader: str = "max") -> list[dict]:
    rows = await db.fetch(
        """select n.id, n.source, n.kind, n.title, n.body, n.link,
                  n.telegram_status, n.created_at,
                  (r.notification_id is not null) as read
           from notifications n
           left join notification_reads r
                  on r.notification_id = n.id and r.reader = $2
           order by n.created_at desc
           limit $1""",
        limit, reader,
    )
    return [dict(r) for r in rows]


async def mark_read(notification_id: int, reader: str = "max") -> bool:
    result = await db.execute(
        """insert into notification_reads (notification_id, reader)
           values ($1, $2) on conflict do nothing""",
        notification_id, reader,
    )
    return result.endswith("1")


async def unread_count(reader: str = "max") -> int:
    row = await db.fetchrow(
        """select count(*) as c from notifications n
           where not exists (select 1 from notification_reads r
                             where r.notification_id = n.id and r.reader = $1)""",
        reader,
    )
    return int(row["c"])
