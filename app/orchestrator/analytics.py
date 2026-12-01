"""Экран «Аналитика»: расход на модели из LiteLLM и посещаемость GA4.

Оба источника читаются напрямую и кэшируются на 10 минут: расход дешёвый,
у GA4 суточная квота. Сбой источника не роняет экран — в ответе появляется
поле error, и виджет честно говорит, что данных нет.

Детальные экраны (А2 конверта 08.09.2026): LiteLLM — по дням, по агентам (тег
metadata.tags или алиас ключа), по моделям, топ-20 дорогих вызовов, бюджеты
ключей; источник — строки SpendLogs через /spend/logs/ui (startTime у LiteLLM —
naive UTC, границы периода считаются в UTC). GA4 — по каждому свойству:
пользователи по дням, топ-10 страниц, каналы и источники, страны, события.
Свойства перечислены здесь: Admin API в проекте сервисного аккаунта не включён
(403 на accountSummaries, проверено 08.09), автообнаружение потоков — после того,
как владелец включит API в консоли Google Cloud. CSV — те же таблицы.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time

import httpx
import jwt

from .config import GA4_PROPERTIES, LITELLM_URL, secret

log = logging.getLogger("orchestrator.analytics")

CACHE_TTL_S = 600
_cache: dict[int, tuple[float, dict]] = {}

GA4_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
GA4_API = "https://analyticsdata.googleapis.com/v1beta"
_ga4_token: tuple[float, str] | None = None


def _days(n: int) -> list[str]:
    today = dt.date.today()
    return [(today - dt.timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


async def _litellm(days: int) -> dict:
    headers = {"Authorization": f"Bearer {secret('litellm_master_key')}"}
    async with httpx.AsyncClient(timeout=15) as c:
        total = (await c.get(f"{LITELLM_URL}/global/spend", headers=headers)).json()
        models = (await c.get(f"{LITELLM_URL}/global/spend/models", headers=headers)).json()
        logs = (await c.get(f"{LITELLM_URL}/spend/logs", headers=headers)).json()
    daily = {d: 0.0 for d in _days(days)}
    for row in logs if isinstance(logs, list) else []:
        d = str(row.get("startTime") or "")[:10]
        if d in daily:
            daily[d] += float(row.get("spend") or 0)
    top = sorted(
        ({"model": m.get("model", "?"), "spend": round(float(m.get("total_spend") or 0), 4)}
         for m in models if isinstance(m, dict)),
        key=lambda x: -x["spend"],
    )[:6]
    return {
        "total": round(float(total.get("spend") or 0), 4),
        "budget": total.get("max_budget"),
        "models": top,
        "daily": [{"date": d, "spend": round(v, 4)} for d, v in daily.items()],
    }


async def _ga4_access_token() -> str:
    global _ga4_token
    now = time.time()
    if _ga4_token and now - _ga4_token[0] < 3000:
        return _ga4_token[1]
    sa = json.loads(secret("ga4_service_account"))
    assertion = jwt.encode(
        {"iss": sa["client_email"], "scope": GA4_SCOPE, "aud": sa["token_uri"],
         "iat": int(now), "exp": int(now) + 3600},
        sa["private_key"], algorithm="RS256",
        headers={"kid": sa["private_key_id"]},
    )
    async with httpx.AsyncClient(timeout=30) as c:
        resp = await c.post(sa["token_uri"], data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        })
    resp.raise_for_status()
    token = resp.json()["access_token"]
    _ga4_token = (now, token)
    return token


async def _ga4(days: int) -> dict:
    token = await _ga4_access_token()
    body = {
        "dateRanges": [{"startDate": f"{days}daysAgo", "endDate": "today"}],
        "dimensions": [{"name": "date"}],
        "metrics": [{"name": "activeUsers"}, {"name": "sessions"}],
    }
    daily = {d.replace("-", ""): 0 for d in _days(days + 1)}
    props = []

    async def one(pid: str, name: str):
        async with httpx.AsyncClient(timeout=30) as c:
            resp = await c.post(
                f"{GA4_API}/properties/{pid}:runReport",
                headers={"Authorization": f"Bearer {token}"}, json=body,
            )
        resp.raise_for_status()
        users = sessions = 0
        for row in resp.json().get("rows", []):
            d = row["dimensionValues"][0]["value"]
            u = int(row["metricValues"][0]["value"] or 0)
            s = int(row["metricValues"][1]["value"] or 0)
            users += u
            sessions += s
            if d in daily:
                daily[d] += u
        props.append({"property": name, "users": users, "sessions": sessions})

    await asyncio.gather(*(one(pid, name) for pid, name in GA4_PROPERTIES.items()))
    props.sort(key=lambda x: -x["users"])
    return {
        "range": f"{days} дней",
        "properties": props,
        "daily": [{"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "users": v}
                  for d, v in sorted(daily.items())],
    }


# ------------------------------------------------------------- детали LiteLLM

_detail_cache: dict[tuple[str, int], tuple[float, dict]] = {}

PERIODS = (7, 14, 30, 90)

# Ключи и теги, за которыми стоит не агент (для таблицы «по агентам»).
_NOT_AGENTS = {"orchestrator"}   # Арчи: подписка Claude Code мимо LiteLLM — пометка на экране
_TAG_TITLES = {"dsh-misha": "Миша Deep (dsh)", "astrocode": "AstroCode — сайт",
               "agent-hermes": "Hermes — профиль default", "agent-dsh": "Миша Deep (dsh)"}


def _agent_label(tags: list[str], alias: str | None) -> tuple[str, str]:
    """(id, подпись) агента по строке журнала: тег бота, иначе алиас ключа."""
    from . import agents
    tag = next((t for t in (tags or []) if t and not t.startswith("User-Agent")), None)
    key = tag or alias or "—"
    if key in ("dsh-misha", "agent-dsh"):
        key = "dsh"            # тег и алиас одного ключа — один агент
    a = agents.get(key)
    if a:
        return key, a["title"]
    return key, _TAG_TITLES.get(key, key)


async def _spend_rows(days: int) -> list[dict]:
    """Строки SpendLogs за период — постранично через /spend/logs/ui (даты UTC)."""
    headers = {"Authorization": f"Bearer {secret('litellm_master_key')}"}
    now = dt.datetime.now(dt.timezone.utc)
    start = (now - dt.timedelta(days=days - 1)).strftime("%Y-%m-%d 00:00:00")
    end = (now + dt.timedelta(days=1)).strftime("%Y-%m-%d 00:00:00")
    rows: list[dict] = []
    async with httpx.AsyncClient(timeout=30) as c:
        page = 1
        while True:
            r = await c.get(f"{LITELLM_URL}/spend/logs/ui", headers=headers,
                            params={"start_date": start, "end_date": end,
                                    "page": page, "page_size": 500})
            r.raise_for_status()
            data = r.json()
            items = data.get("data") or []
            rows.extend(items)
            if page >= int(data.get("total_pages") or 1) or not items or page >= 40:
                break
            page += 1
    return rows


async def _keys() -> list[dict]:
    headers = {"Authorization": f"Bearer {secret('litellm_master_key')}"}
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{LITELLM_URL}/key/list", headers=headers,
                        params={"return_full_object": "true", "page": 1, "size": 100})
        r.raise_for_status()
    return r.json().get("keys") or []


async def litellm_detail(days: int) -> dict:
    rows = await _spend_rows(days)
    daily = {d: {"spend": 0.0, "calls": 0} for d in _days(days)}
    by_agent: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    top: list[dict] = []
    total = 0.0
    for r in rows:
        spend = float(r.get("spend") or 0)
        total += spend
        d = str(r.get("startTime") or "")[:10]
        if d in daily:
            daily[d]["spend"] += spend
            daily[d]["calls"] += 1
        meta = r.get("metadata") or {}
        aid, label = _agent_label(r.get("request_tags") or [], meta.get("user_api_key_alias"))
        tokens = int(r.get("total_tokens") or 0)
        if aid not in _NOT_AGENTS:
            a = by_agent.setdefault(aid, {"id": aid, "agent": label, "spend": 0.0, "calls": 0, "tokens": 0})
            a["spend"] += spend
            a["calls"] += 1
            a["tokens"] += tokens
        model = r.get("model_group") or r.get("model") or "?"
        m = by_model.setdefault(model, {"model": model, "resolves_to": None, "spend": 0.0, "calls": 0, "tokens": 0})
        if r.get("model") and r.get("model") != model:
            m["resolves_to"] = r.get("model")
        m["spend"] += spend
        m["calls"] += 1
        m["tokens"] += tokens
        top.append({
            "time": r.get("startTime"), "agent": label, "model": model,
            "prompt_tokens": int(r.get("prompt_tokens") or 0),
            "completion_tokens": int(r.get("completion_tokens") or 0),
            "spend": round(spend, 5), "duration_ms": r.get("request_duration_ms"),
            "status": r.get("status"),
        })
    top.sort(key=lambda x: -x["spend"])
    budgets = []
    for k in await _keys():
        mb = k.get("max_budget")
        sp = float(k.get("spend") or 0)
        left = (float(mb) - sp) if mb is not None else None
        pct = (100.0 * left / float(mb)) if (mb and left is not None) else None
        budgets.append({
            "alias": k.get("key_alias") or "(без алиаса)", "max_budget": mb,
            "spend": round(sp, 4), "left": round(left, 4) if left is not None else None,
            "pct_left": round(pct, 1) if pct is not None else None,
            "duration": k.get("budget_duration"), "reset_at": k.get("budget_reset_at"),
            "warn": pct is not None and pct < 20,
            "tags": (k.get("metadata") or {}).get("tags") or [],
        })
    budgets.sort(key=lambda b: (b["pct_left"] if b["pct_left"] is not None else 999))
    return {
        "days": days, "total": round(total, 4), "calls": len(rows),
        "daily": [{"date": d, "spend": round(v["spend"], 4), "calls": v["calls"]}
                  for d, v in daily.items()],
        "by_agent": sorted((dict(a, spend=round(a["spend"], 4)) for a in by_agent.values()),
                           key=lambda a: -a["spend"]),
        "by_model": sorted((dict(m, spend=round(m["spend"], 4)) for m in by_model.values()),
                           key=lambda m: -m["spend"]),
        "top": top[:20],
        "budgets": budgets,
        "note": ("Расход Арчи (Оркестратора) в таблицу по агентам НЕ входит: он работает по "
                 "подписке Claude Code, мимо LiteLLM. Его вызовы через шлюз (память, "
                 "альтернатива) видны строкой ключа orchestrator в бюджетах."),
    }


# ----------------------------------------------------------------- детали GA4

_GA4_REPORTS = (
    ("daily", ["date"], ["activeUsers", "sessions"], 100),
    ("pages", ["pagePath"], ["screenPageViews", "activeUsers"], 10),
    ("channels", ["sessionDefaultChannelGroup"], ["sessions", "activeUsers"], 10),
    ("sources", ["sessionSource"], ["sessions"], 10),
    ("countries", ["country"], ["activeUsers"], 10),
    ("events", ["eventName"], ["eventCount"], 25),
)
_LEAD_EVENTS = ("form", "submit", "lead", "contact", "zayavka", "order", "click_phone",
                "click_email", "click_telegram")


async def _ga4_property(token: str, pid: str, name: str, days: int) -> dict:
    """Все отчёты одного свойства одним batchRunReports (до 5 за раз → две пачки)."""
    body = {"requests": [
        {"dateRanges": [{"startDate": f"{days - 1}daysAgo", "endDate": "today"}],
         "dimensions": [{"name": d} for d in dims],
         "metrics": [{"name": m} for m in mets],
         "limit": limit,
         **({"orderBys": [{"dimension": {"dimensionName": "date"}}]} if key == "daily"
            else {"orderBys": [{"metric": {"metricName": mets[0]}, "desc": True}]})}
        for key, dims, mets, limit in _GA4_REPORTS]}
    reports: list[dict] = []
    async with httpx.AsyncClient(timeout=45) as c:
        for chunk in (body["requests"][:5], body["requests"][5:]):
            if not chunk:
                continue
            resp = await c.post(
                f"{GA4_API}/properties/{pid}:batchRunReports",
                headers={"Authorization": f"Bearer {token}"}, json={"requests": chunk},
            )
            resp.raise_for_status()
            reports += resp.json().get("reports") or []
    out: dict = {"property_id": pid, "name": name}
    for (key, dims, mets, _), rep in zip(_GA4_REPORTS, reports):
        rows = []
        for r in rep.get("rows") or []:
            dv = r["dimensionValues"][0]["value"]
            mv = [int(x["value"] or 0) for x in r["metricValues"]]
            rows.append((dv, mv))
        if key == "daily":
            by = {d.replace("-", ""): {"users": 0, "sessions": 0} for d in _days(days)}
            for dv, mv in rows:
                if dv in by:
                    by[dv] = {"users": mv[0], "sessions": mv[1]}
            out["daily"] = [{"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", **v} for d, v in sorted(by.items())]
            out["users"] = sum(v["users"] for v in by.values())
            out["sessions"] = sum(v["sessions"] for v in by.values())
        elif key == "pages":
            out["pages"] = [{"path": dv, "views": mv[0], "users": mv[1]} for dv, mv in rows]
        elif key == "channels":
            out["channels"] = [{"channel": dv, "sessions": mv[0], "users": mv[1]} for dv, mv in rows]
        elif key == "sources":
            out["sources"] = [{"source": dv, "sessions": mv[0]} for dv, mv in rows]
        elif key == "countries":
            out["countries"] = [{"country": dv, "users": mv[0]} for dv, mv in rows]
        else:
            out["events"] = [{"name": dv, "count": mv[0],
                              "lead": any(t in dv.lower() for t in _LEAD_EVENTS)} for dv, mv in rows]
    return out


async def ga4_detail(days: int) -> dict:
    token = await _ga4_access_token()
    results = await asyncio.gather(
        *(_ga4_property(token, pid, name, days) for pid, name in GA4_PROPERTIES.items()),
        return_exceptions=True,
    )
    props = []
    for (pid, name), res in zip(GA4_PROPERTIES.items(), results):
        if isinstance(res, Exception):
            props.append({"property_id": pid, "name": name,
                          "error": f"{type(res).__name__}: {res}"[:200]})
        else:
            props.append(res)
    props.sort(key=lambda p: -(p.get("users") or 0))
    return {"days": days, "properties": props,
            "note": ("Свойства перечислены в приложении (4 сайта). Автообнаружение всех "
                     "потоков GA4 требует включённого Analytics Admin API в проекте сервисного "
                     "аккаунта — сейчас он выключен (403).")}


async def detail(kind: str, days: int = 7, force: bool = False) -> dict:
    days = days if days in PERIODS else 7
    now = time.monotonic()
    hit = _detail_cache.get((kind, days))
    if not force and hit and now - hit[0] < CACHE_TTL_S:
        return hit[1]
    try:
        out = await (litellm_detail(days) if kind == "litellm" else ga4_detail(days))
    except Exception as exc:
        log.warning("детальная аналитика %s недоступна: %s", kind, exc)
        return {"days": days, "error": f"{type(exc).__name__}: {exc}"[:200]}
    _detail_cache[(kind, days)] = (now, out)
    return out


# ------------------------------------------------------------------- CSV

def _csv(rows: list[list]) -> str:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\n")
    for r in rows:
        w.writerow(["" if v is None else v for v in r])
    return "\ufeff" + buf.getvalue()   # BOM — Excel открывает кириллицу без вопросов


def litellm_csv(d: dict) -> str:
    rows: list[list] = [["раздел", "ключ", "значение_1", "значение_2", "значение_3", "значение_4", "значение_5"]]
    for x in d.get("daily", []):
        rows.append(["по дням", x["date"], x["spend"], x["calls"]])
    for x in d.get("by_agent", []):
        rows.append(["по агентам", x["agent"], x["spend"], x["calls"], x["tokens"]])
    for x in d.get("by_model", []):
        rows.append(["по моделям", x["model"], x["spend"], x["calls"], x["tokens"], x.get("resolves_to")])
    for x in d.get("top", []):
        rows.append(["топ вызовов", x["time"], x["agent"], x["model"],
                     x["prompt_tokens"], x["completion_tokens"], x["spend"]])
    for x in d.get("budgets", []):
        rows.append(["бюджеты", x["alias"], x["max_budget"], x["spend"], x["left"], x["pct_left"], x["reset_at"]])
    return _csv(rows)


def ga4_csv(d: dict) -> str:
    rows: list[list] = [["сайт", "раздел", "ключ", "значение_1", "значение_2"]]
    for p in d.get("properties", []):
        n = p["name"]
        if p.get("error"):
            rows.append([n, "ошибка", p["error"]])
            continue
        for x in p.get("daily", []):
            rows.append([n, "по дням", x["date"], x["users"], x["sessions"]])
        for x in p.get("pages", []):
            rows.append([n, "страницы", x["path"], x["views"], x["users"]])
        for x in p.get("channels", []):
            rows.append([n, "каналы", x["channel"], x["sessions"], x["users"]])
        for x in p.get("sources", []):
            rows.append([n, "источники", x["source"], x["sessions"]])
        for x in p.get("countries", []):
            rows.append([n, "страны", x["country"], x["users"]])
        for x in p.get("events", []):
            rows.append([n, "события", x["name"], x["count"], "заявка" if x["lead"] else ""])
    return _csv(rows)


async def snapshot(days: int = 7, force: bool = False) -> dict:
    """Данные обоих виджетов за период; каждый источник падает отдельно и честно."""
    days = max(1, min(90, days))
    now = time.monotonic()
    hit = _cache.get(days)
    if not force and hit and now - hit[0] < CACHE_TTL_S:
        return hit[1]
    out: dict = {"days": days}
    try:
        out["litellm"] = await _litellm(days)
    except Exception as exc:
        log.warning("аналитика LiteLLM недоступна: %s", exc)
        out["litellm"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    if not GA4_PROPERTIES:
        out["ga4"] = {"disabled": True}    # GA4_PROPERTIES empty: the tile is not shown
    else:
        try:
            out["ga4"] = await _ga4(days)
        except Exception as exc:
            log.warning("аналитика GA4 недоступна: %s", exc)
            out["ga4"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    _cache[days] = (now, out)
    return out
