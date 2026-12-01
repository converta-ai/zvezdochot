"""Мост к Оркестратору — Claude Code в headless-режиме.

Границы, заданные владельцем 26.08.2026:
  * инструментов нет вообще (`--tools ""`), сессия чата не имеет ничего общего
    с рабочей сессией Арчи. Мост запускается от `ubuntu`, а `ubuntu` состоит
    в группе docker (A.10 п.7) — включённые инструменты означали бы выполнение
    кода с правами root для любого, кто прошёл Access;
  * `--safe-mode` снимает CLAUDE.md, навыки, плагины, хуки и MCP: контекст
    Арчи-девопса не должен попадать в пользовательский чат;
  * состояние дел приходит текстом в блоке КОНТЕКСТ (см. context.py).

Модели — позиции карточки Арчи (archie.py, решение владельца 07.09.2026):
  * Основная: `claude -p --model <fable|opus|sonnet>` по подписке Max;
  * Альтернатива (включена явно): тот же Claude Code, но через шлюз —
    ANTHROPIC_BASE_URL → LiteLLM, ключ vkey_orchestrator, заголовок
    `x-litellm-tags: orchestrator` — расход виден в SpendLogs тегом;
  * Резерв: упёрлись в лимит подписки — тем же вопросом идём в LiteLLM
    напрямую (chat/completions) на модель позиции fallback.
Выбор модели в ветке снят: позиции общие для всех веток Арчи.
"""
from __future__ import annotations

import asyncio
import shutil
import json
import logging
import os
import uuid
from dataclasses import dataclass

import httpx

from . import archie, context
from .config import (
    BRIDGE_MAX_PARALLEL, BRIDGE_TIMEOUT_S, CHAT_CWD, CLAUDE_BIN,
    FALLBACK_MODEL, LITELLM_URL, secret,
)

log = logging.getLogger("orchestrator.bridge")

SYSTEM_PROMPT = (
    "Ты — Оркестратор Max Squad, помощник владельца внутри его приложения.\n"
    "У тебя НЕТ инструментов: ты не можешь читать файлы, запускать команды, "
    "ходить в сеть или менять что-либо на сервере. Никогда не пытайся вызвать "
    "инструмент и не пиши разметку вызова инструментов в ответе.\n"
    "Всё, что ты знаешь о текущем состоянии дел, приходит в блоке КОНТЕКСТ "
    "внутри сообщения: план на сегодня из календаря, цели и направления. "
    "Если нужных данных в контексте нет — скажи об этом прямо и предложи, "
    "что владелец может сделать сам.\n"
    "Календарь менять ты не можешь: отметки о выполнении и переносы владелец "
    "делает на экране «Календарь и цели», оттуда они уходят в команду cal.\n"
    "Язык — русский, обращение на «ты». Отвечай коротко и по делу, без "
    "извинений и без повторения вопроса."
)

# Признаки того, что сессии для --resume больше нет. Claude Code сам удаляет
# сессии старше 30 дней (cleanupPeriodDays) и отвечает на это
# «No conversation found with session ID: …» с кодом 1 — слова «resume» в этом
# тексте нет, и старые ветки Арчи падали ошибкой вместо новой сессии (23.11.2026).
_LOST_SESSION_MARKERS = ("no conversation found", "resume")


def _looks_like_lost_session(diag: str) -> bool:
    low = diag.lower()
    return any(m in low for m in _LOST_SESSION_MARKERS)


# Признаки исчерпанного лимита подписки. Отдельно от прочих ошибок: только они
# дают право уйти в LiteLLM, всё остальное — честная ошибка.
_LIMIT_MARKERS = (
    "usage limit", "rate limit", "limit reached", "лимит",
    "resets at", "too many requests", "429", "usage credits",
)

# Тег в SpendLogs шлюза для вызовов Claude Code через LiteLLM (позиция alt).
_LITELLM_TAGS = "x-litellm-tags: orchestrator"

_slots = asyncio.Semaphore(BRIDGE_MAX_PARALLEL)
_chat_locks: dict[str, asyncio.Lock] = {}


def _chat_lock(chat_id: str) -> asyncio.Lock:
    lock = _chat_locks.get(chat_id)
    if lock is None:
        lock = _chat_locks[chat_id] = asyncio.Lock()
    return lock


@dataclass(slots=True)
class Answer:
    text: str
    session_id: str
    route: str          # "claude-code" | "litellm"
    model: str
    duration_ms: int
    fallback_reason: str | None = None
    position: str | None = None        # primary | alt | fallback — для журнала
    position_version: int | None = None


def _looks_like_limit(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in _LIMIT_MARKERS)


async def _run_claude(prompt: str, session_id: str, resume: bool,
                      model: str, via_litellm: bool) -> tuple[bool, str, str]:
    """Возвращает (успех, текст, диагностика)."""
    CHAT_CWD.mkdir(parents=True, exist_ok=True)
    args = [
        CLAUDE_BIN, "-p", prompt,
        "--tools", "",
        "--safe-mode",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-chrome",
        "--output-format", "json",
        "--system-prompt", SYSTEM_PROMPT,
        "--model", model,
    ]
    args += ["--resume", session_id] if resume else ["--session-id", session_id]

    env = None
    if via_litellm:
        # Ключ шлюза — в окружение дочернего процесса, не в аргументы (правила проекта).
        env = {**os.environ,
               "ANTHROPIC_BASE_URL": LITELLM_URL,
               "ANTHROPIC_AUTH_TOKEN": secret("vkey_orchestrator"),
               "ANTHROPIC_CUSTOM_HEADERS": _LITELLM_TAGS}

    proc = await asyncio.create_subprocess_exec(
        *args, cwd=str(CHAT_CWD), env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=BRIDGE_TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return False, "", f"истекло время ожидания ({BRIDGE_TIMEOUT_S} с)"

    stderr = err.decode("utf-8", "replace").strip()
    try:
        data = json.loads(out.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        data = None
    if proc.returncode != 0:
        # С --output-format json CLI пишет причину отказа в stdout (result +
        # api_error_status), а stderr пуст. Без этого журнал видел «код 1:», а
        # признаки лимита (429) не доходили до перелива в резерв (23.11.2026:
        # Fable — «out of usage credits», Арчи молчал с 19:26).
        detail = stderr
        if isinstance(data, dict):
            status = data.get("api_error_status")
            parts = [f"[{status}]" if status else "",
                     str(data.get("result") or "").strip(), stderr]
            detail = " ".join(p for p in parts if p)
        return False, "", f"код {proc.returncode}: {detail[:400]}"
    if not isinstance(data, dict):
        return False, "", f"ответ не разобран как JSON: {stderr[:200]}"

    text = (data.get("result") or "").strip()
    if data.get("is_error"):
        return False, text, f"claude вернул ошибку: {text[:400] or data.get('api_error_status')}"
    return True, text, ""


async def _run_litellm(prompt: str, model: str) -> tuple[bool, str, str]:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
    }
    headers = {"Authorization": f"Bearer {secret('vkey_orchestrator')}"}
    try:
        async with httpx.AsyncClient(timeout=BRIDGE_TIMEOUT_S) as client:
            resp = await client.post(
                f"{LITELLM_URL}/v1/chat/completions", json=payload, headers=headers
            )
    except httpx.HTTPError as exc:
        return False, "", f"LiteLLM недоступен: {type(exc).__name__}"
    if resp.status_code != 200:
        return False, "", f"LiteLLM {resp.status_code}: {resp.text[:300]}"
    body = resp.json()
    return True, (body["choices"][0]["message"]["content"] or "").strip(), ""


async def ask(
    text: str,
    *,
    chat_id: str,
    session_id: str | None = None,
    with_context: bool = True,
    extra_context: str | None = None,
    project_context: str | None = None,
    route: dict | None = None,
) -> Answer:
    """Один вопрос — один ответ.

    route — снимок позиций Арчи (archie.route()), взятый вызывающей стороной
    перед открытием записи журнала; без него берётся живой.
    Порядок блоков: ПРОЕКТ → КОНТЕКСТ → изменчивое (память, вложения) →
    сообщение — стабильный префикс для кэша промпта (Пакет 2 п.C).
    """
    if with_context:
        blocks = []
        if project_context:
            blocks.append(project_context.strip())
        blocks.append(await context.build_context())
        if extra_context:
            blocks.append(extra_context.strip())
        blocks.append(text)
        prompt = "\n\n".join(b for b in blocks if b)
    else:
        prompt = text
    loop = asyncio.get_running_loop()
    if route is None:
        try:
            route = await archie.route()
        except Exception as exc:   # база лежит — мост всё равно работает по умолчанию
            log.warning("позиции Арчи недоступны (%s) — иду по подписке", exc)
            route = {"position": "primary", "version": None, "via_litellm": False,
                     "model": "claude-code/fable", "claude_model": "fable",
                     "fallback": {"model": FALLBACK_MODEL, "version": None}}

    async with _chat_lock(chat_id), _slots:
        started = loop.time()
        resume = session_id is not None
        sid = session_id or str(uuid.uuid4())
        via = bool(route.get("via_litellm"))
        model = route["claude_model"]

        # No Claude Code CLI on this host (e.g. the Docker image): talk to LiteLLM
        # directly and say so in the answer metadata — no silent substitution.
        if shutil.which(CLAUDE_BIN) is None:
            fb = route.get("fallback") or {}
            target = route["model"] if via else (fb.get("model") or FALLBACK_MODEL)
            ok, answer, diag = await _run_litellm(prompt, target)
            if not ok:
                raise RuntimeError(f"Claude Code CLI не найден; LiteLLM: {diag}")
            return Answer(answer, sid, "litellm", target,
                          int((loop.time() - started) * 1000),
                          fallback_reason=None if via else "Claude Code CLI не установлен",
                          position=route["position"] if via else "fallback",
                          position_version=route.get("version") if via else fb.get("version"))

        ok, answer, diag = await _run_claude(prompt, sid, resume, model, via)

        # Сессия могла не найтись (перезапуск, чистка истории) — пробуем заново.
        if not ok and resume and _looks_like_lost_session(diag):
            log.warning("сессия %s не найдена, начинаю новую", sid)
            sid = str(uuid.uuid4())
            ok, answer, diag = await _run_claude(prompt, sid, False, model, via)

        if ok:
            return Answer(answer, sid, "litellm" if via else "claude-code", route["model"],
                          int((loop.time() - started) * 1000),
                          position=route["position"], position_version=route.get("version"))

        # Резерв — только для подписки и только по признакам лимита; альтернатива
        # через шлюз падает честной ошибкой, молчаливой подмены нет.
        if not via and (_looks_like_limit(diag) or _looks_like_limit(answer)):
            fb = route.get("fallback") or {}
            fb_model = fb.get("model") or FALLBACK_MODEL
            log.warning("лимит подписки — перелив в LiteLLM (%s)", fb_model)
            ok, answer, fb_diag = await _run_litellm(prompt, fb_model)
            if not ok:
                raise RuntimeError(f"{diag}; запасной путь тоже не сработал: {fb_diag}")
            return Answer(answer, sid, "litellm", fb_model,
                          int((loop.time() - started) * 1000),
                          fallback_reason="исчерпан лимит подписки",
                          position="fallback", position_version=fb.get("version"))

        raise RuntimeError(diag)
