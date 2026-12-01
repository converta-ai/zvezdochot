"""Лимит сообщений в минуту. Счётчик живёт в Redis — переживает перезапуск API."""
from __future__ import annotations

import redis.asyncio as aioredis

from .config import CHAT_RATE_PER_MINUTE, REDIS_URL_TEMPLATE, secret

_client: aioredis.Redis | None = None


def client() -> aioredis.Redis:
    global _client
    if _client is None:
        _client = aioredis.from_url(
            REDIS_URL_TEMPLATE.format(password=secret("redis_password")),
            decode_responses=True,
        )
    return _client


class RateLimited(RuntimeError):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        super().__init__(
            f"слишком часто: не больше {CHAT_RATE_PER_MINUTE} сообщений в минуту, "
            f"повтори через {retry_after} с"
        )


async def check(chat_id: str, limit: int = CHAT_RATE_PER_MINUTE) -> None:
    """Скользящее окно в одну минуту на чат. Превышение — RateLimited."""
    key = f"chat:rate:{chat_id}"
    r = client()
    count = await r.incr(key)
    if count == 1:
        await r.expire(key, 60)
        return
    if count > limit:
        ttl = await r.ttl(key)
        raise RateLimited(max(ttl, 1))


async def ping() -> bool:
    return bool(await client().ping())


async def close() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
