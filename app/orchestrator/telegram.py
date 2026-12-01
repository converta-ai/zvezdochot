"""Отправка в Telegram. Токен знает только этот модуль — агенты вызывают /notify."""
from __future__ import annotations

import logging

import httpx

from .config import TELEGRAM_API, TELEGRAM_OWNER_CHAT_ID, secret

log = logging.getLogger("orchestrator.telegram")


class TelegramRetry(Exception):
    """Временный отказ: 429 или 5xx. Через retry_after секунд можно повторить."""
    def __init__(self, retry_after: int, detail: str):
        self.retry_after = retry_after
        super().__init__(detail)


class TelegramFailed(Exception):
    """Постоянный отказ — повтор не поможет."""


def render(source: str, title: str, body: str | None, link: str | None) -> str:
    parts = [f"<b>{_esc(title)}</b>", f"<i>{_esc(source)}</i>"]
    if body:
        parts.append(_esc(body))
    if link:
        parts.append(_esc(link))
    return "\n".join(parts)


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


async def send(text: str, chat_id: str = TELEGRAM_OWNER_CHAT_ID) -> int:
    """Возвращает message_id. Секрет в аргументы команд не попадает."""
    url = f"{TELEGRAM_API}/bot{secret('telegram_bot_token')}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(url, json=payload)
    except httpx.HTTPError as exc:
        raise TelegramRetry(5, f"сеть: {type(exc).__name__}") from exc

    if resp.status_code == 200:
        return int(resp.json()["result"]["message_id"])

    # Тело ответа может содержать эхо запроса, но не токен: он только в URL.
    detail = resp.text[:300]
    if resp.status_code == 429:
        after = int(resp.json().get("parameters", {}).get("retry_after", 5))
        raise TelegramRetry(after, f"429, retry_after={after}")
    if resp.status_code >= 500:
        raise TelegramRetry(10, f"{resp.status_code}: {detail}")
    raise TelegramFailed(f"{resp.status_code}: {detail}")
