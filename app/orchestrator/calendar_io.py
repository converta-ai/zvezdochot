"""Единственный путь к календарю — через `cal`.

Своего чтения YAML здесь нет намеренно: приёмка «приложение показывает тот же день,
что cal today» держится только до тех пор, пока других путей не существует.
Каждая запись (`report`, `move`) делает коммит силами самого cal.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from .config import CAL_BIN, CALENDAR_DIR

CAL_TIMEOUT_S = 30


class CalError(RuntimeError):
    def __init__(self, args: list[str], code: int, stderr: str):
        self.code = code
        self.stderr = stderr
        super().__init__(f"cal {' '.join(args)} → код {code}: {stderr.strip()[:400]}")


async def run_cal(*args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        *([sys.executable] if CAL_BIN.endswith(".py") else []), CAL_BIN, *args,
        env={**os.environ, "CALENDAR_DIR": str(CALENDAR_DIR)},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=CAL_TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        raise CalError(list(args), -1, "истекло время ожидания")
    if proc.returncode != 0:
        raise CalError(list(args), proc.returncode or -1, err.decode("utf-8", "replace"))
    return out.decode("utf-8", "replace")


async def run_cal_json(*args: str) -> Any:
    raw = await run_cal(*args, "--json")
    return json.loads(raw)


async def today() -> dict:
    return await run_cal_json("today")


async def week(name: str | None = None) -> dict:
    return await run_cal_json("week", name) if name else await run_cal_json("week")


async def today_text() -> str:
    return await run_cal("today")


async def report(task_id: str, status: str, note: str) -> str:
    return await run_cal("report", task_id, "--status", status, "--note", note)


async def move(task_id: str, to: str, reason: str) -> str:
    return await run_cal("move", task_id, "--to", to, "--reason", reason)
