"""HTTP-слой приложения Max Squad.

Шаг 2.7 — сам сервис и проверка здоровья. Шаг «уведомления» — /notify и лента.
Прикладные маршруты календаря и чата и фронт приезжают следующими шагами плана.
"""
from __future__ import annotations

import asyncio
import json
import logging
import pathlib
from hmac import compare_digest
from contextlib import asynccontextmanager

import datetime as _dt

from fastapi import Body, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import (
    __version__, access, agents, analytics, approvals, archie, bridge, calendar_io, canon,
    chat, context, db, files, library, mail, meta, notify, office, outbox, projects, ratelimit, work,
)
from .config import (
    ACCESS_AUD, ACCESS_EXEMPT_PREFIXES, ACCESS_HEADER, ACCESS_TEAM_DOMAIN, ARCHIE_CLAUDE_MODELS, CHAT_CWD, CLAUDE_BIN,
    CODE_SERVER_URL, FILES_MAX_BYTES, LIBRARY_DIR, ORCHESTRATOR_ROOT, OWNER_NAME, SERVICE_LINKS, WEB_DIR,
    SecretMissing, secret,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# httpx на INFO пишет каждый запрос с полным адресом, а у Telegram токен бота —
# в пути (/bot<токен>/sendMessage): с 26.08 он оседал в journald и /var/log/syslog.
# На WARNING строки запросов уходят, предупреждения и ошибки остаются. Ошибки
# отправки токена не содержат (telegram.py: тип исключения или тело ответа).
# Решение владельца 23.11.2026, вместе с ротацией токена.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
log = logging.getLogger("orchestrator")

_tasks: set[asyncio.Task] = set()


@asynccontextmanager
async def lifespan(app: FastAPI):
    CHAT_CWD.mkdir(parents=True, exist_ok=True)
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    try:
        # Дельта 5: обмены, прерванные перезапуском, закрываются до приёма трафика.
        await chat.recover_interrupted()
    except Exception as exc:
        log.error("recovery-проход не удался, зависшие обмены могли остаться: %s", exc)
    try:
        # Карточки проектов и агентов — из канона (CANON_DIR), реестр
        # собеседников заполняется здесь; без него ветки не с кем вести.
        await canon.sync(force=True)
    except Exception as exc:
        log.error("канон не прочитан, экраны «Проекты» и «Мои агенты» пусты: %s", exc)
    try:
        purged = files.purge_trash()
        if purged:
            log.info("корзина Библиотеки: удалено насовсем %d (старше %d дн)", purged, files.FILES_TRASH_DAYS)
    except Exception as exc:
        log.warning("корзина Библиотеки не почистилась: %s", exc)
    task = asyncio.create_task(notify.worker(), name="notify-worker")
    _tasks.add(task)
    log.info("Оркестратор %s поднят, каталог сессий чата %s", __version__, CHAT_CWD)
    yield
    for t in _tasks:
        t.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)
    await db.close()
    await ratelimit.close()


app = FastAPI(title="Max Squad — Оркестратор", version=__version__, lifespan=lifespan)


@app.middleware("http")
async def check_access(request: Request, call_next):
    """Личность из Cloudflare Access — на каждом запросе, кроме /health."""
    if not request.url.path.startswith(ACCESS_EXEMPT_PREFIXES):
        token = request.headers.get(ACCESS_HEADER)
        try:
            request.state.identity = access.identity(token)
        except access.AccessDenied as exc:
            if token is None:
                # Отличаем «Cloudflare не прислал заголовок» от «прислал чужой»:
                # чинится это по-разному. Имена заголовков — не секрет, значения не пишем.
                cf = sorted(h for h in request.headers if h.lower().startswith("cf-"))
                log.warning("отказано: %s (%s) | заголовки Cloudflare: %s",
                            exc, request.url.path, cf or "нет ни одного")
            else:
                log.warning("отказано: %s (%s)", exc, request.url.path)
            return JSONResponse({"detail": f"доступ закрыт: {exc}"}, status_code=403)
    return await call_next(request)


# ------------------------------------------------------------------ здоровье

async def _probe(name: str, coro):
    try:
        return name, {"ok": True, "detail": await coro}
    except Exception as exc:
        return name, {"ok": False, "detail": f"{type(exc).__name__}: {exc}"[:300]}


async def _probe_cal() -> str:
    d = (await calendar_io.today()).get("day") or {}
    return d.get("date") or "дня в календаре нет"


async def _probe_redis() -> str:
    await ratelimit.ping()
    return "pong"


async def _probe_db() -> str:
    await db.ping()
    row = await db.fetchrow("select count(*) as c from schema_migrations")
    return f"миграций применено: {row['c']}"


async def _probe_claude() -> str:
    import shutil
    if shutil.which(CLAUDE_BIN) is None:
        return "CLI не установлен — чат идёт через LiteLLM (FALLBACK_MODEL)"
    proc = await asyncio.create_subprocess_exec(
        CLAUDE_BIN, "--version",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError("claude --version вернул ошибку")
    return out.decode().strip()


_build_cache: str | None = None


async def _build() -> str:
    """Штамп сборки UI: последний коммит, коснувшийся app/ (данные календаря
    коммитятся поверх и сборкой не являются). Считается один раз на процесс."""
    global _build_cache
    if _build_cache is None:
        try:
            proc = await asyncio.create_subprocess_exec(
                "git", "-C", str(ORCHESTRATOR_ROOT), "log", "-1",
                "--format=%h · %cd", "--date=format:%d.%m %H:%M", "--", "app",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await proc.communicate()
            _build_cache = out.decode().strip() or "неизвестно"
        except Exception:
            _build_cache = "неизвестно"
    return _build_cache


@app.get("/health")
async def health() -> dict:
    """Только чтение и без обращения к моделям — можно звать сколько угодно."""
    names = ("cal", "db", "redis", "claude")
    checks = dict(await asyncio.gather(
        _probe("cal", _probe_cal()),
        _probe("db", _probe_db()),
        _probe("redis", _probe_redis()),
        _probe("claude", _probe_claude()),
    ))
    checks["access"] = access.status()
    return {
        # Незаданный Access — предупреждение, а не FAIL: замок стоит на стороне
        # Cloudflare, здесь проверка вторая. Но молчать об этом нельзя.
        "ok": all(checks[n]["ok"] for n in names),
        "version": __version__,
        "build": await _build(),
        "checks": {**{n: checks[n] for n in names}, "access": checks["access"]},
    }


@app.get("/health/bridge")
async def health_bridge() -> dict:
    """Живая проверка моста. Тратит лимит подписки — звать точечно, не по таймеру."""
    answer = await bridge.ask(
        "Ответь ровно одним словом: работает",
        chat_id="health", with_context=False,
    )
    return {
        "ok": True,
        "route": answer.route,
        "model": answer.model,
        "duration_ms": answer.duration_ms,
        "answer": answer.text[:200],
        "fallback_reason": answer.fallback_reason,
    }


# --------------------------------------------------------------- уведомления

class NotifyIn(BaseModel):
    source: str = Field(min_length=1, max_length=64,
                        description="id агента-источника из calendar/owners.yml")
    kind: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    body: str | None = Field(default=None, max_length=4000)
    link: str | None = Field(default=None, max_length=500)


def _check_notify_token(request: Request) -> None:
    """Агенты входят по токену: заголовка Cloudflare Access у них быть не может.

    Закрыто по умолчанию — нет секрета, нет приёма. Открытый /notify означал бы,
    что любой процесс на хосте может слать владельцу в Telegram что угодно.
    """
    try:
        expected = secret("notify_token")
    except SecretMissing as exc:
        raise HTTPException(503, "notify_token не задан — приём событий закрыт") from exc
    got = (request.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
    # Сравниваем байтами: compare_digest на строке с кириллицей бросает TypeError,
    # и неверный токен превращался бы в 500 вместо честного 401.
    if not got or not compare_digest(got.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(401, "нужен заголовок Authorization: Bearer <notify_token>")


@app.post("/notify", status_code=201)
async def post_notify(request: Request, payload: NotifyIn = Body(...)) -> dict:
    """Единственный вход для агентов. Токен Telegram агенту не выдаётся."""
    _check_notify_token(request)
    row = await notify.create(
        payload.source, payload.kind, payload.title, payload.body, payload.link
    )
    return {"id": row["id"], "telegram_status": row["telegram_status"]}


@app.get("/api/notifications")
async def get_notifications(limit: int = Query(50, ge=1, le=200)) -> dict:
    items = await notify.feed(limit=limit)
    return {"items": items, "unread": await notify.unread_count()}


@app.post("/api/notifications/{notification_id}/read")
async def post_read(notification_id: int = Path(ge=1)) -> dict:
    row = await db.fetchrow("select id from notifications where id = $1", notification_id)
    if row is None:
        raise HTTPException(404, "уведомления с таким id нет")
    changed = await notify.mark_read(notification_id)
    return {"id": notification_id, "read": True, "changed": changed,
            "unread": await notify.unread_count()}


# ------------------------------------------------------------------ календарь
#
# Всё, что здесь есть, — обёртки над `cal`. Своего чтения YAML нет намеренно:
# приёмка «приложение показывает тот же день, что cal today» держится только
# до тех пор, пока других путей к календарю не существует.

@app.get("/api/calendar/today")
async def calendar_today() -> dict:
    try:
        return await calendar_io.today()
    except calendar_io.CalError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/calendar/day/{date}")
async def calendar_day(date: str) -> dict:
    try:
        return await calendar_io.run_cal_json("day", date)
    except calendar_io.CalError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/calendar/week")
async def calendar_week(name: str | None = Query(None, description="например W01")) -> dict:
    try:
        return await calendar_io.week(name)
    except calendar_io.CalError as exc:
        raise HTTPException(502, str(exc)) from exc


class ReportIn(BaseModel):
    task_id: str = Field(min_length=1, max_length=32)
    status: str = Field(default="done")
    note: str | None = Field(default=None, max_length=500)


@app.post("/api/calendar/report")
async def calendar_report(payload: ReportIn = Body(...)) -> dict:
    """Чек-бокс на экране. У `cal report` примечание обязательно, поэтому,
    если владелец ничего не написал, подставляем отметку со временем (TZ)."""
    note = payload.note or (
        f"отмечено в приложении, {context.dt.datetime.now(context.KYIV):%H:%M}"
    )
    try:
        out = await calendar_io.report(payload.task_id, payload.status, note)
    except calendar_io.CalError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "task_id": payload.task_id, "status": payload.status,
            "note": note, "cal": out.strip()}


class MoveIn(BaseModel):
    task_id: str = Field(min_length=1, max_length=32)
    to: str = Field(min_length=10, max_length=10, description="YYYY-MM-DD")
    reason: str | None = Field(default=None, max_length=500)


@app.post("/api/calendar/move")
async def calendar_move(payload: MoveIn = Body(...)) -> dict:
    reason = payload.reason or "перенесено в приложении"
    try:
        out = await calendar_io.move(payload.task_id, payload.to, reason)
    except calendar_io.CalError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "task_id": payload.task_id, "to": payload.to,
            "reason": reason, "cal": out.strip()}


@app.get("/api/goals")
async def goals() -> dict:
    return context.goals_map()


# ----------------------------------------------------------------------- чат

class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    file_ids: list[str] = Field(default_factory=list, max_length=10,
                                description="id файлов из библиотеки")


class ChatNew(BaseModel):
    """Новая ветка: собеседник, проект или оба сразу. Проектную ветку без
    явного собеседника ведёт Оркестратор. Модель в ветке не выбирается:
    у Арчи — позиции его карточки, у остальных — профиль обёртки."""
    agent: str | None = Field(default=None, max_length=32, description="id из /api/agents")
    project: str | None = Field(default=None, max_length=64, description="id из /api/projects")


class ChatPatch(BaseModel):
    mode: str | None = Field(default=None, pattern="^(plan|act)$",
                             description="режим ветки (чат v1.5): plan, act или null — оба выключены")
    agent: str | None = Field(default=None, max_length=32,
                              description="сменить собеседника ветки (пункт 3 постановки 28.08)")
    participants: list[str] | None = Field(
        default=None, max_length=3,
        description="конференция v1: дополнительные агенты ветки, отвечают по очереди")


@app.get("/api/agents")
async def get_agents() -> dict:
    """Собеседники — из канона: Агенты/ROSTER.md + CHARACTERS.md. Сменился коммит
    канона — список пересобирается до ответа."""
    await canon.ensure_fresh()
    return {"items": agents.catalogue(), "groups": agents.groups(),
            "canon": await canon.status()}


@app.get("/api/office/state")
async def get_office_state() -> dict:
    """Снимок сцены «Офис»: состояния агентов, доска, n8n, источники (решение владельца 08.09).
    Снимок собирается не чаще раза в 3 с — вкладки делят один."""
    await canon.ensure_fresh()
    return await office.snapshot()


@app.get("/api/agents/{agent_id}/avatar")
async def get_agent_avatar(agent_id: str):
    """Портрет бота — avatar.png из папки роли канона (Agents/Hermes/<роль>/).
    Нет файла — 404, интерфейс показывает инициалы."""
    a = agents.get(agent_id)
    path = canon.avatar_path(agent_id, a.get("wrapper", "")) if a else None
    if path is None:
        raise HTTPException(404, "портрета в каноне нет")
    return FileResponse(str(path), media_type="image/png",
                        headers={"Cache-Control": "private, max-age=300"})


@app.get("/api/chats")
async def get_chats() -> dict:
    return {"items": await chat.chats(), "latest": await chat.latest_chat()}


@app.post("/api/chats", status_code=201)
async def post_chat(payload: ChatNew = Body(...)) -> dict:
    if not payload.agent and not payload.project:
        raise HTTPException(400, "нужен собеседник или проект")
    try:
        chat_id = await chat.create(payload.agent, payload.project)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"id": chat_id, "agent": payload.agent, "project": payload.project}


@app.patch("/api/chats/{chat_id}")
async def patch_chat(chat_id: str, payload: ChatPatch = Body(...)) -> dict:
    """Режим, участники и собеседник запоминаются за веткой, не за сеансом браузера."""
    ch = await chat.get(chat_id)
    if ch is None:
        raise HTTPException(404, "ветки с таким id нет")
    if "mode" in payload.model_fields_set:
        # null здесь — осознанное «оба тумблера выключены», а не «поле не прислали».
        try:
            return await chat.set_mode(chat_id, payload.mode)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    if payload.participants is not None:
        try:
            return await chat.set_participants(chat_id, payload.participants)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
    if payload.agent:
        if agents.get(payload.agent) is None:
            raise HTTPException(404, f"нет собеседника «{payload.agent}»")
        try:
            return await chat.set_agent(chat_id, payload.agent)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
    raise HTTPException(400, "нужно поле mode, participants или agent")


@app.get("/api/chats/{chat_id}/messages")
async def get_messages(chat_id: str, limit: int = Query(100, ge=1, le=500)) -> dict:
    return {"items": await chat.history(chat_id, limit)}


@app.post("/api/chats/{chat_id}/messages")
async def post_message(chat_id: str, payload: ChatIn = Body(...)) -> dict:
    try:
        return await chat.send(chat_id, payload.text, payload.file_ids)
    except ratelimit.RateLimited as exc:
        raise HTTPException(429, str(exc), headers={"Retry-After": str(exc.retry_after)}) from exc
    except agents.NotConnected as exc:
        # 501, а не 500: это не поломка, а честное «этого ещё нет».
        raise HTTPException(501, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"ответ не получен: {exc}"[:400]) from exc


@app.post("/api/chats/{chat_id}/retry")
async def retry_message(chat_id: str) -> dict:
    """Дельта 5: ручной повтор последнего прерванного обмена — тот же вопрос,
    тот же пузырь ответа, новая запись в журнале вызовов."""
    try:
        return await chat.retry(chat_id)
    except ratelimit.RateLimited as exc:
        raise HTTPException(429, str(exc), headers={"Retry-After": str(exc.retry_after)}) from exc
    except agents.NotConnected as exc:
        raise HTTPException(501, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        # 409: повторять нечего — последний обмен жив или удался.
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"повтор не удался: {exc}"[:400]) from exc


# ------------------------------------------------------------- модели Арчи
#
# §3 конверта 07.09.2026: общего экрана «Слоты моделей» нет, модели настраиваются
# только у Арчи, внутри его карточки, и только с панели владельца (Access) —
# маршрута /agent/* для этого нет и не должно появиться.

class ArchieModelIn(BaseModel):
    value: str | None = Field(default=None, max_length=120,
                              description="primary: fable|opus|sonnet; остальные — model_name из /model/info; пусто = не назначено")
    enabled: bool | None = Field(default=None, description="только для alt: включить альтернативу")


@app.get("/api/archie/models")
async def get_archie_models() -> dict:
    """Позиции моделей Арчи и живой каталог шлюза по модальностям. Каталог
    недоступен — позиции всё равно отдаются, выбор честно пустой."""
    out = {"items": await archie.rows(),
           "claude_models": [{"id": mid, "title": title} for mid, title in ARCHIE_CLAUDE_MODELS],
           "route": await archie.route()}
    try:
        out["gateway"] = await archie.gateway_catalogue()
    except Exception as exc:
        out["gateway"] = {}
        out["gateway_error"] = f"{type(exc).__name__}: {exc}"[:200]
    return out


@app.put("/api/archie/models/{position}")
async def put_archie_model(position: str, payload: ArchieModelIn = Body(...)) -> dict:
    """Настройка позиции (админ — владелец). Каждое изменение поднимает версию;
    следующий вызов Арчи идёт уже по новому значению."""
    try:
        return await archie.set_position(position, payload.value, payload.enabled)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ------------------------------------------------------------------ проекты
#
# Карточки — из канона (Projects/*/BRIEF.md); в приложении они не редактируются.

@app.get("/api/projects")
async def get_projects() -> dict:
    await canon.ensure_fresh()
    return {"items": await projects.catalogue(), "canon": await canon.status()}


@app.post("/api/canon/refresh")
async def post_canon_refresh() -> dict:
    """Кнопка «Обновить из канона»: git pull в клоне и пересборка карточек.
    Pull не удался (сеть, ключ) — карточки всё равно пересобираются из того,
    что на диске, а причина возвращается честно."""
    ok, out = await canon.pull()
    result = await canon.sync(force=True)
    return {"pulled": ok, "git": out[-400:], **result, "status": await canon.status()}


@app.get("/api/analytics")
async def get_analytics(days: int = Query(7, ge=1, le=90)) -> dict:
    """Экран H: расход LiteLLM и GA4 за период, кэш 10 минут;
    сбой источника — полем error."""
    return await analytics.snapshot(days)


@app.get("/api/analytics/{kind}")
async def get_analytics_detail(kind: str, days: int = Query(7, ge=1, le=90)) -> dict:
    """Детальные экраны (А2, 08.09): kind — litellm | ga4; период 7/14/30/90."""
    if kind not in ("litellm", "ga4"):
        raise HTTPException(404, "детали есть только для litellm и ga4")
    return await analytics.detail(kind, days)


@app.get("/api/analytics/{kind}/csv")
async def get_analytics_csv(kind: str, days: int = Query(7, ge=1, le=90)):
    """Экспорт таблиц детального экрана — те же данные, тот же кэш."""
    if kind not in ("litellm", "ga4"):
        raise HTTPException(404, "экспорт есть только для litellm и ga4")
    d = await analytics.detail(kind, days)
    if d.get("error"):
        raise HTTPException(502, d["error"])
    body = analytics.litellm_csv(d) if kind == "litellm" else analytics.ga4_csv(d)
    name = f"{kind}-{d.get('days', days)}d-{_dt.date.today().isoformat()}.csv"
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/journal")
async def get_journal(limit: int = Query(50, ge=1, le=200)) -> dict:
    """Журнал вызовов (дельта 5) для кнопки «Журнал» на экране агентов."""
    rows = await db.fetch(
        """select j.id, j.started_at, j.finished_at, j.status, j.caller,
                  j.route, j.model, j.slot, j.slot_version, j.duration_ms,
                  j.error, c.title as chat_title, p.name as project_name
           from call_journal j
           left join chats c on c.id = j.chat_id
           left join projects p on p.id = c.project_id
           order by j.started_at desc
           limit $1""",
        limit,
    )
    return {"items": [dict(r) for r in rows]}


@app.get("/api/library/counts")
async def library_counts() -> dict:
    """Экран «Библиотека»: живые счётчики по категориям."""
    return await library.counts()


# ---------------------------------------------------- библиотека: файлы
#
# Партия Б конверта 08.09.2026: двухпанельный файловый менеджер по белому списку
# корней (files.py). Только за Access и только для владельца — у /agent/* этих
# маршрутов нет. Каждая операция и каждый отказ — в file_journal.

def _files_error(exc: Exception, who: str, op: str, src=None, dst=None):
    """FilesError → HTTP; выход за корень — отдельной строкой журнала."""
    if isinstance(exc, files.Denied):
        return files.journal(who, "denied", src=src, dst=dst, ok=False, detail=f"{op}: {exc}")
    if isinstance(exc, files.FilesError):
        return files.journal(who, op, src=src, dst=dst, ok=False, detail=str(exc))
    return None


async def _files_call(request: Request, op: str, coro, src=None, dst=None):
    who = _who(request)
    try:
        return await coro
    except files.FilesError as exc:
        j = _files_error(exc, who, op, src, dst)
        if j is not None:
            await j
        raise HTTPException(exc.status, str(exc)) from exc


@app.get("/api/files/roots")
async def files_roots() -> dict:
    out = await files.roots_payload()
    out["code_server"] = CODE_SERVER_URL
    return out


@app.get("/api/files/list")
async def files_list(request: Request, root: str = Query(..., max_length=16),
                     path: str = Query("", max_length=1000), hidden: bool = False) -> dict:
    return await _files_call(request, "list", files.listing(root, path, hidden), src=(root, path))


@app.get("/api/files/raw")
async def files_raw(request: Request, root: str = Query(..., max_length=16),
                    path: str = Query(..., max_length=1000), download: bool = False):
    who = _who(request)
    try:
        data, mime = await files.read_bytes(root, path, who, "download" if download else "read")
    except files.FilesError as exc:
        j = _files_error(exc, who, "read", (root, path))
        if j is not None:
            await j
        raise HTTPException(exc.status, str(exc)) from exc
    name = path.rsplit("/", 1)[-1]
    from urllib.parse import quote
    disp = ("attachment" if download else "inline") + f"; filename*=UTF-8''{quote(name)}"
    # html и svg — только как вложение или в песочнице iframe: скрипты из файла не запускаем
    if mime in ("text/html", "image/svg+xml") and not download:
        mime = "text/plain; charset=utf-8"
    return Response(content=data, media_type=mime,
                    headers={"Content-Disposition": disp, "X-Content-Type-Options": "nosniff",
                             "Cache-Control": "private, no-store"})


@app.get("/api/files/text")
async def files_text(request: Request, root: str = Query(..., max_length=16),
                     path: str = Query(..., max_length=1000)) -> dict:
    out = await _files_call(request, "read", files.read_text(root, path), src=(root, path))
    out["versions"] = await files.versions(root, path)
    return out


class FileTextIn(BaseModel):
    root: str = Field(max_length=16)
    path: str = Field(max_length=1000)
    text: str = Field(max_length=2 * 1024 * 1024)


@app.put("/api/files/text")
async def files_write_text(request: Request, payload: FileTextIn = Body(...)) -> dict:
    return await _files_call(request, "write",
                             files.write_text(_who(request), payload.root, payload.path, payload.text),
                             src=(payload.root, payload.path))


@app.put("/api/files/upload")
async def files_upload(request: Request, root: str = Query(..., max_length=16),
                       path: str = Query("", max_length=1000), name: str = Query(..., max_length=255)) -> dict:
    """Тело запроса — сам файл (без multipart). Потолок FILES_MAX_BYTES, тип по содержимому."""
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > FILES_MAX_BYTES:
            raise HTTPException(413, f"файл больше {FILES_MAX_BYTES // 1024 // 1024} МБ")
        chunks.append(chunk)
    data = b"".join(chunks)
    return await _files_call(request, "upload", files.upload(_who(request), root, path, name, data),
                             dst=(root, f"{path}/{name}" if path else name))


class FileOpIn(BaseModel):
    op: str = Field(pattern="^(mkdir|rename|copy|move|delete)$")
    root: str = Field(max_length=16)
    path: str = Field("", max_length=1000)
    name: str | None = Field(default=None, max_length=255)
    dst_root: str | None = Field(default=None, max_length=16)
    dst_path: str | None = Field(default=None, max_length=1000)


@app.post("/api/files/op")
async def files_op(request: Request, p: FileOpIn = Body(...)) -> dict:
    who = _who(request)
    if p.op == "mkdir":
        return await _files_call(request, "mkdir", files.mkdir(who, p.root, p.path, p.name or ""),
                                 dst=(p.root, p.path))
    if p.op == "rename":
        return await _files_call(request, "rename", files.rename(who, p.root, p.path, p.name or ""),
                                 src=(p.root, p.path))
    if p.op == "delete":
        return await _files_call(request, "delete", files.delete_to_trash(who, p.root, p.path),
                                 src=(p.root, p.path))
    return await _files_call(request, p.op,
                             files.transfer(who, p.op, p.root, p.path, p.dst_root or "", p.dst_path or ""),
                             src=(p.root, p.path), dst=(p.dst_root or "", p.dst_path or ""))


@app.post("/api/files/trash/{item_id}/restore")
async def files_restore(request: Request, item_id: str) -> dict:
    return await _files_call(request, "restore", files.restore_from_trash(_who(request), item_id),
                             src=("trash", item_id))


@app.delete("/api/files/trash/{item_id}")
async def files_purge(request: Request, item_id: str) -> dict:
    await _files_call(request, "purge", files.purge_trash_item(_who(request), item_id), src=("trash", item_id))
    return {"ok": True}


@app.get("/api/files/versions")
async def files_versions(request: Request, root: str = Query(..., max_length=16),
                         path: str = Query(..., max_length=1000), id: str | None = Query(None, max_length=32)) -> dict:
    if id:
        return await _files_call(request, "read", _version_payload(root, path, id), src=(root, path))
    return {"items": await files.versions(root, path)}


async def _version_payload(root: str, path: str, vid: str) -> dict:
    return {"text": await files.version_text(root, path, vid)}


@app.get("/api/files/journal")
async def files_journal(limit: int = Query(100, ge=1, le=500)) -> dict:
    return {"items": await files.journal_rows(limit)}


# ------------------------------------------------------------- утверждение

class DecisionIn(BaseModel):
    action: str = Field(description="approve | reject | revision | reopen")
    comment: str | None = Field(default=None, max_length=2000)


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=2000)


@app.get("/api/approvals")
async def get_approvals() -> dict:
    """Экран F: очередь материалов от агентов (файл из outbox = карточка)."""
    return {"items": await approvals.catalogue()}


@app.post("/api/approvals/{approval_id}/decision")
async def post_decision(approval_id: str, payload: DecisionIn = Body(...)) -> dict:
    try:
        return await approvals.decide(approval_id, payload.action, payload.comment)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/approvals/{approval_id}/comments")
async def post_appr_comment(approval_id: str, payload: CommentIn = Body(...)) -> dict:
    try:
        return await approvals.add_comment(approval_id, payload.body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# --------------------------------------------------------------- библиотека
#
# Файл приходит телом запроса, имя — параметром: multipart потребовал бы ещё одну
# зависимость ради ровно того же результата. Один запрос — один файл, поэтому
# перетаскивание пачки на экране библиотеки — это пачка запросов.

@app.post("/api/library/upload", status_code=201)
async def upload_file(
    request: Request,
    name: str = Query(min_length=1, max_length=200, description="имя файла"),
    chat_id: str | None = Query(None, description="ветка, из которой пришёл файл"),
    project_id: str | None = Query(None),
) -> dict:
    source = "chat" if chat_id else "upload"
    try:
        return await library.save_stream(
            request.stream(),
            filename=name,
            mime=request.headers.get("content-type", ""),
            chat_id=chat_id, project_id=project_id, source=source,
        )
    except library.TooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/library/files")
async def list_files(category: str | None = Query(None),
                     limit: int = Query(200, ge=1, le=1000)) -> dict:
    if category and category not in library.CATEGORIES:
        raise HTTPException(400, "нет такой категории")
    return {"items": await library.listing(category, limit),
            "counts": await library.counts(),
            "categories": library.CATEGORIES}


@app.get("/api/library/files/{file_id}/raw")
async def download_file(file_id: str):
    card = await library.get(file_id)
    if card is None:
        raise HTTPException(404, "файла с таким id нет")
    path = pathlib.Path(card["path"])
    if not path.is_file():
        raise HTTPException(410, "карточка есть, а файла на диске нет")
    return FileResponse(path, media_type=card["mime"] or "application/octet-stream",
                        filename=card["title"])


@app.delete("/api/library/files/{file_id}")
async def delete_file(file_id: str) -> dict:
    if not await library.soft_delete(file_id):
        raise HTTPException(404, "файла с таким id нет")
    return {"ok": True, "id": file_id}


# ------------------------------------------------------------------ участники

# ------------------------------------------------- модель данных v2 (этап 1, шаг 5)
#
# work_items / tasks / stars / exemplars / табло. Экранов нет — только данные.
# Два входа: /api/* под Access (Владелец), /agent/* по notify_token (агенты) —
# тот же контур, что и /notify: без токена приёма нет.

def _who(request: Request) -> str:
    ident = getattr(request.state, "identity", None) or {}
    return ident.get("email") or "max"


class WorkItemIn(BaseModel):
    project: str | None = Field(default=None, max_length=120)
    agent_source: str = Field(min_length=1, max_length=64)
    kind: str = Field(min_length=1, max_length=16)
    title: str = Field(min_length=1, max_length=300)
    status: str = Field(default="draft", max_length=24)
    planned_date: _dt.date | None = None
    planned_hour: int | None = Field(default=None, ge=0, le=23)
    calendar_task_id: str | None = Field(default=None, pattern=r"^T-\d{4,}$")
    library_ref: str | None = Field(default=None, max_length=36)
    comment: str | None = Field(default=None, max_length=4000)


class WorkItemStatusIn(BaseModel):
    status: str = Field(min_length=1, max_length=24)
    comment: str | None = Field(default=None, max_length=4000)


class TaskIn(BaseModel):
    agent_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=300)
    prompt_version_id: str | None = Field(default=None, max_length=200)
    calendar_task_id: str | None = Field(default=None, pattern=r"^T-\d{4,}$")
    status: str = Field(default="new", max_length=16)
    report_text: str | None = Field(default=None, max_length=20000)


class TaskFinishIn(BaseModel):
    status: str = Field(min_length=1, max_length=16)
    report_text: str | None = Field(default=None, max_length=20000)


class StarsIn(BaseModel):
    stars: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=2000)


class ExemplarIn(BaseModel):
    role: str = Field(min_length=1, max_length=64)
    library_ref: str | None = Field(default=None, max_length=36)
    prompt_version_id: str | None = Field(default=None, max_length=200)
    stars: int | None = Field(default=None, ge=1, le=5)
    why: str | None = Field(default=None, max_length=2000)


async def _create_work_item(payload: WorkItemIn) -> dict:
    try:
        return await work.create_work_item(**payload.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


async def _create_task(payload: TaskIn) -> dict:
    try:
        return await work.create_task(**payload.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/work-items")
async def get_work_items(status: str | None = Query(default=None, max_length=24),
                         limit: int = Query(100, ge=1, le=500)) -> dict:
    try:
        return {"items": await work.list_work_items(status, limit)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/work-items", status_code=201)
async def post_work_item(payload: WorkItemIn = Body(...)) -> dict:
    return await _create_work_item(payload)


@app.patch("/api/work-items/{item_id}/status")
async def patch_work_item_status(item_id: str = Path(min_length=36, max_length=36),
                                 payload: WorkItemStatusIn = Body(...)) -> dict:
    try:
        row = await work.set_work_item_status(item_id, payload.status, payload.comment)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if row is None:
        raise HTTPException(404, "карточки с таким id нет")
    return row


@app.get("/api/tasks")
async def get_tasks(agent_id: str | None = Query(default=None, max_length=64),
                    limit: int = Query(100, ge=1, le=500)) -> dict:
    return {"items": await work.list_tasks(agent_id, limit)}


@app.post("/api/tasks", status_code=201)
async def post_task(payload: TaskIn = Body(...)) -> dict:
    return await _create_task(payload)


@app.post("/api/tasks/{task_id}/stars", status_code=201)
async def post_task_stars(request: Request, task_id: str = Path(min_length=36, max_length=36),
                          payload: StarsIn = Body(...)) -> dict:
    try:
        return await work.give_stars(task_id, payload.stars, _who(request), payload.comment)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/leaderboard")
async def get_leaderboard() -> dict:
    return {"items": await work.leaderboard(),
            "prompt_versions": await work.prompt_version_stats()}


@app.get("/api/exemplars")
async def get_exemplars(role: str | None = Query(default=None, max_length=64)) -> dict:
    return {"items": await work.list_exemplars(role)}


@app.post("/api/exemplars", status_code=201)
async def post_exemplar(request: Request, payload: ExemplarIn = Body(...)) -> dict:
    try:
        return await work.create_exemplar(set_by=_who(request), **payload.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# Вход агентов — по notify_token, как /notify. Агент заявляет материал
# и заводит/закрывает свою задачу; звёзды и эталоны — только владелец.

@app.post("/agent/work-items", status_code=201)
async def agent_post_work_item(request: Request, payload: WorkItemIn = Body(...)) -> dict:
    _check_notify_token(request)
    return await _create_work_item(payload)


@app.post("/agent/tasks", status_code=201)
async def agent_post_task(request: Request, payload: TaskIn = Body(...)) -> dict:
    _check_notify_token(request)
    return await _create_task(payload)


@app.patch("/agent/tasks/{task_id}")
async def agent_patch_task(request: Request, task_id: str = Path(min_length=36, max_length=36),
                           payload: TaskFinishIn = Body(...)) -> dict:
    _check_notify_token(request)
    try:
        row = await work.finish_task(task_id, payload.status, payload.report_text)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if row is None:
        raise HTTPException(404, "задачи с таким id нет")
    return row


# ------------------------------------------------------------------- почта
#
# Вход Worker'а — POST /inbox по notify_token: Access на нём не работает,
# заголовок ставит край Cloudflare только на запросы через туннель, а письма
# приходят снаружи (см. mail.py). Чтение и разбор — под Access, как /api/*.

MAIL_BODY_MAX = 1_000_000


class MailIn(BaseModel):
    domain: str = Field(min_length=3, max_length=253)
    to_addr: str = Field(min_length=3, max_length=320)
    from_addr: str = Field(min_length=3, max_length=320)
    subject: str | None = Field(default=None, max_length=500)
    body: str | None = Field(default=None, max_length=MAIL_BODY_MAX)
    received_at: _dt.datetime | None = None


class MailPatch(BaseModel):
    status: str | None = Field(default=None, max_length=16)
    kind: str | None = Field(default=None, max_length=16)


@app.post("/inbox", status_code=201)
async def post_inbox(request: Request, payload: MailIn = Body(...)) -> dict:
    """Приём письма от почтового воркера. Тело — в библиотеку, ссылка — в inbox."""
    _check_notify_token(request)
    return await mail.receive(
        domain=payload.domain, to_addr=payload.to_addr, from_addr=payload.from_addr,
        subject=payload.subject, body=payload.body, received_at=payload.received_at,
    )


@app.get("/api/inbox")
async def get_inbox(status: str | None = Query(None, max_length=16),
                    kind: str | None = Query(None, max_length=16),
                    limit: int = Query(100, ge=1, le=500)) -> dict:
    return {"items": await mail.listing(status, kind, limit),
            "counts": await mail.counts()}


@app.get("/api/inbox/{inbox_id}")
async def get_inbox_one(inbox_id: str = Path(min_length=36, max_length=36)) -> dict:
    """Входящее целиком: шапка и тело (А1, 08.09)."""
    row = await mail.get(inbox_id)
    if row is None:
        raise HTTPException(404, "письма с таким id нет")
    return row


@app.patch("/api/inbox/{inbox_id}")
async def patch_inbox(inbox_id: str = Path(min_length=36, max_length=36),
                      payload: MailPatch = Body(...)) -> dict:
    if payload.status is None and payload.kind is None:
        raise HTTPException(400, "нужно поле status или kind")
    row = None
    try:
        if payload.status is not None:
            row = await mail.set_status(inbox_id, payload.status)
        if payload.kind is not None:
            row = await mail.set_kind(inbox_id, payload.kind)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if row is None:
        raise HTTPException(404, "письма с таким id нет")
    return row


# --------------------------------------------------------- исходящая почта
#
# Жёсткое правило постановки владельца от 06.09.2026: ни один агент не отправляет
# письмо сам. Путь только draft → approved → sent, и переход делает владелец через
# Access. Поэтому маршрутов два уровня: /agent/outbox заводит черновик по
# notify_token и больше ничего не умеет, а одобрение и отправка живут на
# /api/outbox под Access. Функция отправки вызывается только из перехода
# approved → sent (outbox.approve_and_send) — см. outbox.py.


class OutboxIn(BaseModel):
    to_address: str = Field(min_length=3, max_length=320)
    subject: str = Field(min_length=1, max_length=500)
    body_html: str = Field(min_length=1, max_length=1_000_000)
    body_text: str = Field(min_length=1, max_length=1_000_000)
    created_by: str = Field(min_length=1, max_length=64)
    thread_id: str | None = Field(default=None, min_length=36, max_length=36)
    work_item_id: str | None = Field(default=None, min_length=36, max_length=36)


class OutboxPatch(BaseModel):
    """Одно из трёх: одобрить (= отправить), отменить, поправить текст."""
    action: str | None = Field(default=None, pattern=r"^(approve|cancel)$")
    to_address: str | None = Field(default=None, min_length=3, max_length=320)
    subject: str | None = Field(default=None, min_length=1, max_length=500)
    body_html: str | None = Field(default=None, min_length=1, max_length=1_000_000)
    body_text: str | None = Field(default=None, min_length=1, max_length=1_000_000)


async def _create_outbox_draft(payload: OutboxIn) -> dict:
    try:
        return await outbox.create_draft(**payload.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/outbox")
async def get_outbox(status: str | None = Query(None, max_length=16),
                     limit: int = Query(100, ge=1, le=500)) -> dict:
    try:
        items = await outbox.listing(status, limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"items": items, "counts": await outbox.counts(),
            "daily": await outbox.daily_usage(), "bounce_7d": await outbox.bounce_rate(),
            # Подпись подставляется при отправке, а не лежит в теле черновика:
            # экран показывает её отдельным блоком, чтобы было видно, что уйдёт.
            "signature": outbox.signature()}


@app.get("/api/outbox/{outbox_id}")
async def get_outbox_one(outbox_id: str = Path(min_length=36, max_length=36)) -> dict:
    """Письмо целиком, как его соберёт путь отправки: From, Кому, Тема, тело
    и подпись (текст и html), статус, версии с diff (А1, 08.09)."""
    row = await outbox.get(outbox_id)
    if row is None:
        raise HTTPException(404, "письма с таким id нет")
    return row


@app.post("/api/outbox", status_code=201)
async def post_outbox(payload: OutboxIn = Body(...)) -> dict:
    """Черновик. Отправки здесь нет — она только в PATCH с action=approve."""
    return await _create_outbox_draft(payload)


@app.patch("/api/outbox/{outbox_id}")
async def patch_outbox(request: Request, outbox_id: str = Path(min_length=36, max_length=36),
                       payload: OutboxPatch = Body(...)) -> dict:
    edits = {k: v for k, v in
             (("to_address", payload.to_address), ("subject", payload.subject),
              ("body_html", payload.body_html), ("body_text", payload.body_text))
             if v is not None}
    if payload.action is None and not edits:
        raise HTTPException(400, "нужно поле action (approve | cancel) или текст письма")
    if payload.action is not None and edits:
        raise HTTPException(400, "правка текста и решение — разными запросами: "
                                 "иначе неясно, что именно одобрено")
    try:
        if payload.action == "approve":
            return await outbox.approve_and_send(outbox_id, _who(request))
        if payload.action == "cancel":
            row = await outbox.cancel(outbox_id)
        else:
            row = await outbox.edit_draft(outbox_id, edited_by=_who(request), **edits)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except outbox.DailyLimitReached as exc:
        raise HTTPException(429, str(exc)) from exc
    except outbox.OutboxError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if row is None:
        raise HTTPException(404, "письма с таким id нет")
    return row


@app.post("/agent/outbox", status_code=201)
async def agent_post_outbox(request: Request, payload: OutboxIn = Body(...)) -> dict:
    """Единственный маршрут исходящей почты, доступный агентам, — черновик.

    Одобрения и отправки у /agent/* нет и не должно появиться: письмо клиенту
    выпускает владелец, а не агент (правила проекта).
    """
    _check_notify_token(request)
    return await _create_outbox_draft(payload)


@app.get("/api/owners")
async def get_owners() -> dict:
    """Состав Max Squad — из calendar/owners.yml, а не из списка в коде."""
    return context.owners_map()


# ---------------------------------------------------------------- состав экранов

@app.get("/api/config.js", include_in_schema=False)
async def config_js() -> Response:
    """Instance settings the static UI needs before it renders (links, owner name).
    Under /api/ so the service worker never caches it."""
    body = "window.APP_CONFIG = " + json.dumps(
        {"service_links": SERVICE_LINKS, "owner_name": OWNER_NAME,
         "access_team_domain": ACCESS_TEAM_DOMAIN, "access_aud": ACCESS_AUD}, ensure_ascii=False) + ";"
    return Response(body, media_type="application/javascript",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/meta")
async def get_meta() -> dict:
    return meta.payload()


# ------------------------------------------------------------------- фронт
#
# Монтируется последним: маршруты выше объявлены раньше и потому выигрывают.
# html=True отдаёт index.html на «/».

app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
