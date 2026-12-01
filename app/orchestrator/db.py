"""Пул соединений с базой platform."""
from __future__ import annotations

import asyncpg

from .config import PG_DSN_TEMPLATE, secret

_pool: asyncpg.Pool | None = None


async def pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            PG_DSN_TEMPLATE.format(password=secret("pg_platform_password")),
            min_size=1, max_size=8, command_timeout=10,
        )
    return _pool


async def fetch(query: str, *args) -> list[asyncpg.Record]:
    return await (await pool()).fetch(query, *args)


async def fetchrow(query: str, *args) -> asyncpg.Record | None:
    return await (await pool()).fetchrow(query, *args)


async def execute(query: str, *args) -> str:
    return await (await pool()).execute(query, *args)


async def ping() -> str:
    return await (await pool()).fetchval("select 'ok'")


async def close() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
