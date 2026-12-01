"""Экран «Офис»: снимок состояния бригады для игровой сцены.

Решение владельца 08.09.2026, проектный документ —
дизайн-документ офиса (автомат состояний, источники данных).

Принцип — снимок, а не поток событий: вкладка опрашивает GET /api/office/state
раз в 5 с и ведёт персонажей к текущей цели; сервер собирает снимок не чаще
раза в SNAPSHOT_TTL_S и отдаёт всем вкладкам один и тот же.

Ничего не выдумывается: нет источника — состояние `unknown` с причиной.
Источники:
  * доска kanban Hermes — SQLite внутри контейнера hermes, `docker exec` +
    `sqlite3` только для чтения (0,08 с; CLI `hermes kanban list` — 1,17 с).
    Схема — внутренняя для Hermes: перед запросом сверяются колонки
    KANBAN_COLUMNS, расхождение → источник `unknown` с текстом, не падение.
    Что проверять после обновления hermes — журнал решений;
  * call_journal — обмены в чате приложения (running / error) для всех агентов;
  * agent_leaderboard — звёзды, раз в STARS_TTL_S (меняются редко);
  * n8n — публичный API по ключу `n8n_api_key` (вариант А); ключа нет — лампа
    `unknown`. `/health/bridge` в снимок не входит: он тратит лимит подписки.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import json
import logging
import time
from zoneinfo import ZoneInfo

import httpx

from . import agents, db, work
from .config import TIMEZONE, SecretMissing, secret

log = logging.getLogger("orchestrator.office")

KYIV = ZoneInfo(TIMEZONE)
BOARDS: tuple[str, ...] = ("archie",)
HERMES_CONTAINER = "hermes"
HERMES_USER = "hermes"
N8N_URL = "http://127.0.0.1:5678"
ARCHIE_CREATED_BY = "archie"

SNAPSHOT_TTL_S = 3.0        # чаще снимок не собирается — вкладки делят один
STARS_TTL_S = 60.0
N8N_TTL_S = 10.0
EXEC_TIMEOUT_S = 3          # docker exec: висящий контейнер не должен подвесить снимок
LOOKBACK_S = 2 * 86400      # карточки и запуски старше — сцене не нужны

HEARTBEAT_STALE_S = 600     # running без heartbeat дольше — не «работает», а unknown
ERROR_WINDOW_BOTS_S = 1800  # crashed / timed_out / gave_up / protocol_violation
ERROR_WINDOW_CHAT_S = 900   # call_journal.status = 'error'
LONG_WORK_S = 1200          # подсостояние long: «потянулся»
DELIVERED_WINDOW_S = 120    # сценка «повесил стикер»
DISPATCH_WINDOW_S = 120     # Арчи выходит к столу бота после новой карточки

# Без этих колонок снимок не собрать. Список сверяется с pragma table_info.
KANBAN_COLUMNS: dict[str, tuple[str, ...]] = {
    "tasks": ("id", "title", "assignee", "status", "created_by", "created_at", "started_at",
              "completed_at", "last_heartbeat_at", "consecutive_failures", "last_failure_error",
              "block_kind"),
    "task_runs": ("id", "task_id", "profile", "status", "outcome", "started_at", "ended_at", "error"),
    "task_events": ("id", "task_id", "kind", "created_at"),
}
ERROR_OUTCOMES = ("crashed", "timed_out", "gave_up")
ERROR_EVENTS = ("protocol_violation", "crashed", "timed_out", "gave_up", "blocked")
GOOD_OUTCOMES = ("completed", "done", "success")
WORKING = "running"
REVIEW = "review"
ASSIGNED = ("todo", "ready", "scheduled")
DONE = "done"
BLOCKED = "blocked"

# Скрипт для python3 контейнера: argv[1] — JSON с колонками и параметрами, дальше доски.
_READER = r'''
import json, sqlite3, sys, time
req = json.loads(sys.argv[1]); boards = sys.argv[2:]
since = time.time() - float(req.pop("_lookback")); ev = tuple(req.pop("_events"))
out = {}
for board in boards:
    path = "/opt/data/kanban/boards/%s/kanban.db" % board
    try:
        c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        cols = {t: [r[1] for r in c.execute("pragma table_info(%s)" % t)] for t in req}
        missing = {t: [x for x in req[t] if x not in cols[t]] for t in req}
        missing = {t: m for t, m in missing.items() if m}
        if missing:
            out[board] = {"ok": False, "why": "в kanban нет колонок: " + json.dumps(missing, ensure_ascii=False)}
            continue
        def rows(t, where, args):
            q = "select %s from %s where %s" % (",".join(req[t]), t, where)
            return [dict(zip(req[t], r)) for r in c.execute(q, args)]
        out[board] = {"ok": True,
            "tasks": rows("tasks", "status != 'archived' and (completed_at is null or completed_at > ?)", (since,)),
            "runs": rows("task_runs", "ended_at is null or ended_at > ?", (since,)),
            "events": rows("task_events", "kind in (%s) and created_at > ?" % ",".join("?" * len(ev)), (*ev, since))}
    except Exception as e:
        out[board] = {"ok": False, "why": "%s: %s" % (type(e).__name__, e)}
print(json.dumps(out, ensure_ascii=False))
'''


# ------------------------------------------------------------------ источники

async def read_board() -> dict:
    """Доска kanban через docker exec + sqlite ro. {"ok", "why", "boards": {доска: {...}}}."""
    req = {k: list(v) for k, v in KANBAN_COLUMNS.items()}
    req["_lookback"] = LOOKBACK_S
    req["_events"] = list(ERROR_EVENTS)
    argv = ["docker", "exec", "-u", HERMES_USER, HERMES_CONTAINER, "python3", "-c", _READER,
            json.dumps(req), *BOARDS]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as exc:
        return {"ok": False, "why": f"docker exec: {exc}", "boards": {}}
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=EXEC_TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return {"ok": False, "why": f"контейнер hermes не ответил за {EXEC_TIMEOUT_S} с", "boards": {}}
    if proc.returncode != 0:
        detail = err.decode("utf-8", "replace").strip()[:200]
        return {"ok": False, "why": f"docker exec rc={proc.returncode}: {detail}", "boards": {}}
    try:
        boards = json.loads(out.decode("utf-8"))
    except ValueError as exc:
        return {"ok": False, "why": f"ответ читалки не JSON: {exc}", "boards": {}}
    bad = [f"{b}: {v.get('why')}" for b, v in boards.items() if not v.get("ok")]
    return {"ok": bool(boards) and not bad, "why": "; ".join(bad) or None, "boards": boards}


async def read_journal() -> dict:
    """Обмены в чате приложения: кто отвечает сейчас, у кого недавняя ошибка."""
    try:
        rows = await db.fetch(
            """select caller, status, started_at, finished_at, error
               from call_journal
               where status = 'running' or started_at > now() - interval '30 minutes'
                  or id = (select max(id) from call_journal
                           where caller = 'orchestrator' and status <> 'running')
               order by started_at desc""")
    except Exception as exc:  # noqa: BLE001 — источник молчит → unknown, не 500
        return {"ok": False, "why": f"call_journal: {exc.__class__.__name__}: {exc}", "rows": []}
    return {"ok": True, "why": None, "rows": [dict(r) for r in rows]}


_stars_cache: dict = {"at": 0.0, "value": None}
_n8n_cache: dict = {"at": 0.0, "value": None}


async def read_stars() -> dict:
    """Табло звёзд по агентам, кэш STARS_TTL_S."""
    if _stars_cache["value"] is not None and time.monotonic() - _stars_cache["at"] < STARS_TTL_S:
        return _stars_cache["value"]
    try:
        rows = await work.leaderboard()
        value = {"ok": True, "why": None,
                 "by_agent": {r["agent_id"]: {"total": r["total"], "avg": r["avg"],
                                              "tasks_count": r["tasks_count"],
                                              "rated_count": r["rated_count"],
                                              "streak": r["current_streak"]} for r in rows}}
    except Exception as exc:  # noqa: BLE001
        value = {"ok": False, "why": f"agent_leaderboard: {exc.__class__.__name__}: {exc}", "by_agent": {}}
    _stars_cache.update(at=time.monotonic(), value=value)
    return value


async def read_n8n() -> dict:
    """Лампа станка: активные исполнения n8n по ключу API. Нет ключа — unknown."""
    if _n8n_cache["value"] is not None and time.monotonic() - _n8n_cache["at"] < N8N_TTL_S:
        return _n8n_cache["value"]
    value = await _n8n_fetch()
    _n8n_cache.update(at=time.monotonic(), value=value)
    return value


async def _n8n_fetch() -> dict:
    try:
        key = secret("n8n_api_key")
    except SecretMissing:
        return {"ok": False, "state": "unknown", "why": "нет ключа API n8n (secrets/n8n_api_key)"}
    headers = {"X-N8N-API-KEY": key, "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(base_url=N8N_URL, timeout=3.0, headers=headers) as cli:
            ex = await cli.get("/api/v1/executions", params={"limit": 50})
            wf = await cli.get("/api/v1/workflows", params={"active": "true", "limit": 50})
    except httpx.HTTPError as exc:
        return {"ok": False, "state": "unknown", "why": f"n8n не отвечает: {exc.__class__.__name__}"}
    if ex.status_code == 401:
        return {"ok": False, "state": "unknown", "why": "ключ API n8n не принят (401)"}
    if ex.status_code != 200:
        return {"ok": False, "state": "unknown", "why": f"n8n: HTTP {ex.status_code}"}
    try:
        data = ex.json().get("data") or []
    except ValueError:
        return {"ok": False, "state": "unknown", "why": "n8n: ответ не JSON"}
    running = [e for e in data
               if e.get("status") in ("running", "new", "waiting")
               or (e.get("finished") is False and not e.get("stoppedAt"))]
    active = None
    if wf.status_code == 200:
        try:
            active = len(wf.json().get("data") or [])
        except ValueError:
            active = None
    return {"ok": True, "state": "active" if running else "idle", "why": None,
            "running": len(running), "active_workflows": active}


# ------------------------------------------------------------------ вывод состояний

def _ts(v) -> _dt.datetime | None:
    """epoch секунд (kanban) или datetime (Postgres) → aware UTC."""
    if v is None:
        return None
    if isinstance(v, _dt.datetime):
        return v if v.tzinfo else v.replace(tzinfo=_dt.timezone.utc)
    try:
        return _dt.datetime.fromtimestamp(float(v), tz=_dt.timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _iso(t: _dt.datetime | None) -> str | None:
    return t.isoformat(timespec="seconds") if t else None


def _card(t: dict, board: str) -> dict:
    return {"id": t["id"], "title": t.get("title"), "status": t.get("status"), "board": board,
            "created_at": _iso(_ts(t.get("created_at"))),
            "started_at": _iso(_ts(t.get("started_at"))),
            "completed_at": _iso(_ts(t.get("completed_at")))}


def _pick_card(tasks: list[tuple[dict, str]], now: _dt.datetime) -> tuple[dict, str] | None:
    """Текущая карточка бота: running > review > blocked > назначена > недавно done."""
    def rank(item):
        t, _ = item
        s = t.get("status")
        if s == WORKING:
            r = 0
        elif s == REVIEW:
            r = 1
        elif s == BLOCKED:
            r = 2
        elif s in ASSIGNED:
            r = 3
        elif s == DONE:
            r = 4
        else:
            r = 5
        return (r, -(_ts(t.get("created_at")) or now).timestamp())
    return min(tasks, key=rank) if tasks else None


def _bot_error(tasks: list[tuple[dict, str]], runs: dict, events: dict, now: _dt.datetime) -> dict | None:
    """Ошибка воркера: blocked-карточка, или свежий плохой запуск/событие без хорошего после."""
    for t, board in tasks:
        if t.get("status") == BLOCKED:
            return {"kind": "blocked", "card": t["id"], "board": board,
                    "text": (t.get("last_failure_error") or t.get("block_kind") or "карточка заблокирована")[:300],
                    "at": _iso(_ts(t.get("started_at")) or _ts(t.get("created_at")))}
    window = now - _dt.timedelta(seconds=ERROR_WINDOW_BOTS_S)
    bad: list[tuple[_dt.datetime, dict]] = []
    good: list[_dt.datetime] = []
    for t, board in tasks:
        for r in runs.get(t["id"], ()):
            at = _ts(r.get("ended_at")) or _ts(r.get("started_at"))
            if at is None:
                continue
            if r.get("outcome") in ERROR_OUTCOMES:
                bad.append((at, {"kind": r["outcome"], "card": t["id"], "board": board,
                                 "text": (r.get("error") or "")[:300], "at": _iso(at)}))
            elif r.get("outcome") in GOOD_OUTCOMES:
                good.append(at)
        for e in events.get(t["id"], ()):
            at = _ts(e.get("created_at"))
            if at is None or e.get("kind") not in ERROR_EVENTS:
                continue
            bad.append((at, {"kind": e["kind"], "card": t["id"], "board": board, "text": "", "at": _iso(at)}))
        done_at = _ts(t.get("completed_at"))
        if done_at:
            good.append(done_at)
    if not bad:
        return None
    at, mark = max(bad, key=lambda x: x[0])
    if at < window:
        return None
    if any(g > at for g in good):
        return None
    return mark


def _chat(journal_rows: list[dict], agent_id: str, now: _dt.datetime) -> dict:
    """Обмены агента в чате: running-обмен и последняя ошибка без ok после."""
    running = None
    last_err = None
    last_ok = None
    for r in journal_rows:
        if r.get("caller") != agent_id:
            continue
        at = _ts(r.get("started_at"))
        st = r.get("status")
        if st == "running" and (running is None or (at and at > running)):
            running = at
        elif st == "error" and (last_err is None or (at and at > last_err[0])):
            last_err = (at, r)
        elif st == "ok" and (last_ok is None or (at and at > last_ok)):
            last_ok = at
    error = None
    if last_err and last_err[0] and last_err[0] > now - _dt.timedelta(seconds=ERROR_WINDOW_CHAT_S):
        if not (last_ok and last_ok > last_err[0]):
            error = {"kind": "chat_error", "text": (last_err[1].get("error") or "")[:300],
                     "at": _iso(last_err[0])}
    return {"running_since": running, "error": error}


def _bridge_hint(journal_rows: list[dict], now: _dt.datetime) -> dict:
    """Честная подсказка про мост Арчи: не проверялся, вот последний обмен и его исход."""
    last = None
    for r in journal_rows:
        if r.get("caller") != "orchestrator" or r.get("status") == "running":
            continue
        at = _ts(r.get("started_at"))
        if at and (last is None or at > last[0]):
            last = (at, r.get("status"))
    hint = {"checked": False,
            "note": "мост не проверялся: /health/bridge тратит лимит подписки, судим по журналу обменов"}
    if last:
        hint["last_exchange"] = {"at": _iso(last[0]), "status": last[1],
                                 "age_min": int((now - last[0]).total_seconds() // 60)}
    else:
        hint["last_exchange"] = None
    return hint


def derive(registry: list[dict], board: dict, journal: dict, stars: dict, n8n: dict,
           now: _dt.datetime | None = None) -> dict:
    """Чистая функция: источники → снимок. Правила — DESIGN.md §1.2–1.3."""
    now = now or _dt.datetime.now(_dt.timezone.utc)
    day_start = now.astimezone(KYIV).replace(hour=0, minute=0, second=0, microsecond=0)

    by_assignee: dict[str, list[tuple[dict, str]]] = {}
    runs: dict[str, list[dict]] = {}
    events: dict[str, list[dict]] = {}
    counts = {"running": 0, "review": 0, "ready": 0, "blocked": 0, "done_today": 0}
    running_assignees: list[str] = []
    dispatch: tuple[_dt.datetime, dict, str] | None = None
    if board.get("ok"):
        for bname, b in board["boards"].items():
            for t in b.get("tasks", []):
                if t.get("assignee"):
                    by_assignee.setdefault(t["assignee"], []).append((t, bname))
                s = t.get("status")
                if s == WORKING:
                    counts["running"] += 1
                    if t.get("assignee") and t["assignee"] not in running_assignees:
                        running_assignees.append(t["assignee"])
                elif s == REVIEW:
                    counts["review"] += 1
                elif s in ASSIGNED:
                    counts["ready"] += 1
                elif s == BLOCKED:
                    counts["blocked"] += 1
                elif s == DONE:
                    done_at = _ts(t.get("completed_at"))
                    if done_at and done_at >= day_start:
                        counts["done_today"] += 1
                created = _ts(t.get("created_at"))
                if (t.get("created_by") == ARCHIE_CREATED_BY and created
                        and created > now - _dt.timedelta(seconds=DISPATCH_WINDOW_S)
                        and (dispatch is None or created > dispatch[0])):
                    dispatch = (created, t, bname)
            for r in b.get("runs", []):
                runs.setdefault(r.get("task_id"), []).append(r)
            for e in b.get("events", []):
                events.setdefault(e.get("task_id"), []).append(e)

    stars_by = stars.get("by_agent", {}) if stars.get("ok") else {}
    jrows = journal.get("rows", []) if journal.get("ok") else []
    out_agents: dict[str, dict] = {}

    for a in registry:
        aid = a["id"]
        hermes = a.get("wrapper") == "hermes"
        st = stars_by.get(aid) or {"total": 0, "avg": None, "tasks_count": 0, "rated_count": 0, "streak": 0}
        cur: dict = {"state": "idle", "since": None, "card": None, "via": None, "error": None,
                     "stars": st, "done_today": 0, "last_done": None, "why": None}
        tasks = by_assignee.get(aid, [])
        done = [(t, b) for t, b in tasks if t.get("status") == DONE and _ts(t.get("completed_at"))]
        if done:
            t, b = max(done, key=lambda x: _ts(x[0]["completed_at"]))
            cur["last_done"] = _card(t, b)
            cur["done_today"] = sum(1 for t2, _ in done if _ts(t2["completed_at"]) >= day_start)

        if not a.get("connected", True):
            cur.update(state="off", why=a.get("why") or "не подключён")
            out_agents[aid] = cur
            continue
        if hermes and not board.get("ok"):
            cur.update(state="unknown", why=f"kanban: {board.get('why') or 'нет данных'}")
            out_agents[aid] = cur
            continue
        if not hermes and not journal.get("ok"):
            cur.update(state="unknown", why=f"журнал обменов: {journal.get('why') or 'нет данных'}")
            out_agents[aid] = cur
            continue

        chat = _chat(jrows, aid, now) if journal.get("ok") else {"running_since": None, "error": None}
        err = (_bot_error(tasks, runs, events, now) if hermes else None) or chat["error"]
        if err:
            cur.update(state="error", error=err, since=err.get("at"))
            out_agents[aid] = cur
            continue

        picked = _pick_card(tasks, now)
        card = _card(*picked) if picked else None
        t = picked[0] if picked else None
        status = t.get("status") if t else None

        if status == WORKING:
            hb = _ts(t.get("last_heartbeat_at")) or _ts(t.get("started_at")) or _ts(t.get("created_at"))
            if hb and hb < now - _dt.timedelta(seconds=HEARTBEAT_STALE_S):
                mins = int((now - hb).total_seconds() // 60)
                cur.update(state="unknown", card=card,
                           why=f"карточка running, heartbeat {mins} мин назад")
            else:
                since = _ts(t.get("started_at")) or _ts(t.get("created_at"))
                cur.update(state="working", via="kanban", card=card, since=_iso(since),
                           long=bool(since and since < now - _dt.timedelta(seconds=LONG_WORK_S)))
        elif chat["running_since"]:
            since = chat["running_since"]
            cur.update(state="working", via="chat", card=card, since=_iso(since),
                       long=since < now - _dt.timedelta(seconds=LONG_WORK_S))
        elif status == REVIEW:
            cur.update(state="review", card=card, since=_iso(_ts(t.get("started_at")) or _ts(t.get("created_at"))))
        elif status in ASSIGNED:
            cur.update(state="assigned", card=card, since=_iso(_ts(t.get("created_at"))))
        elif status == DONE and _ts(t.get("completed_at")) > now - _dt.timedelta(seconds=DELIVERED_WINDOW_S):
            cur.update(state="delivered", card=card, since=_iso(_ts(t.get("completed_at"))))
        else:
            cur["since"] = cur["last_done"]["completed_at"] if cur["last_done"] else None

        if aid == "orchestrator" and dispatch and cur["state"] in ("idle", "working"):
            created, t2, b2 = dispatch
            cur.update(state="dispatching", to=t2.get("assignee"), card=_card(t2, b2), since=_iso(created))
        if aid == "orchestrator":
            # Мост не проверяется снимком (/health/bridge тратит лимит подписки) — говорим об этом
            # прямо и показываем последний реальный обмен, чтобы лежащий мост был виден по дате.
            cur["bridge"] = _bridge_hint(jrows, now)
        if aid == "dsh":
            cur["note"] = "работа в панели dsh приложению не видна"
        out_agents[aid] = cur

    n8n_state = n8n.get("state", "unknown") if n8n else "unknown"
    return {
        "ts": _iso(now),
        "day": day_start.date().isoformat(),
        "agents": out_agents,
        "board": {**counts, "running_assignees": running_assignees},
        "n8n": {"state": n8n_state, "running": n8n.get("running"),
                "active_workflows": n8n.get("active_workflows"), "why": n8n.get("why")},
        "sources": {
            "kanban": {"ok": bool(board.get("ok")), "why": board.get("why")},
            "journal": {"ok": bool(journal.get("ok")), "why": journal.get("why")},
            "stars": {"ok": bool(stars.get("ok")), "why": stars.get("why")},
            "n8n": {"ok": bool(n8n.get("ok")), "why": n8n.get("why")},
        },
    }


# ------------------------------------------------------------------ снимок с кэшем

_snap: dict = {"at": 0.0, "value": None}
_lock = asyncio.Lock()


async def snapshot() -> dict:
    """Снимок сцены; не чаще раза в SNAPSHOT_TTL_S, вкладки делят один."""
    async with _lock:
        if _snap["value"] is not None and time.monotonic() - _snap["at"] < SNAPSHOT_TTL_S:
            return _snap["value"]
        board, journal, stars, n8n = await asyncio.gather(
            read_board(), read_journal(), read_stars(), read_n8n())
        value = derive(agents.catalogue(), board, journal, stars, n8n)
        ages = {"kanban": 0, "journal": 0,
                "stars": int(time.monotonic() - _stars_cache["at"]),
                "n8n": int(time.monotonic() - _n8n_cache["at"])}
        for k, age in ages.items():
            value["sources"][k]["age_s"] = age
        _snap.update(at=time.monotonic(), value=value)
        return value
