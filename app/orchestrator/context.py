"""Блок КОНТЕКСТ для промта чата.

Мост поднимает Claude Code без инструментов, поэтому всё, что модель знает
о текущем состоянии дел, приходит текстом внутри сообщения: план на сегодня
из `cal today`, цели и сводка по направлениям из calendar/goals.yml.
"""
from __future__ import annotations

import datetime as dt
from functools import lru_cache
from zoneinfo import ZoneInfo

import yaml

from . import calendar_io
from .config import CALENDAR_DIR, TIMEZONE

KYIV = ZoneInfo(TIMEZONE)   # local time of the plan (TZ in .env)
_STATUS_RU = {
    "planned": "запланировано", "in_progress": "в работе", "done": "сделано",
    "moved": "перенесено", "dropped": "снято", "blocked": "заблокировано",
}


@lru_cache(maxsize=1)
def _goals_raw() -> dict:
    with (CALENDAR_DIR / "goals.yml").open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


@lru_cache(maxsize=1)
def _owners_raw() -> dict:
    with (CALENDAR_DIR / "owners.yml").open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def goals_map() -> dict:
    """Карта целей для экрана и для контекста: цели, слои, узлы."""
    raw = _goals_raw()
    return {
        "version": raw.get("version"),
        "updated": str(raw.get("updated", "")),
        "goals": raw.get("goals", {}),
        "layers": raw.get("layers", {}),
        "nodes": raw.get("nodes", {}),
        "milestones": raw.get("milestones", {}),
        "gates": raw.get("gates", {}),
    }


def owners_map() -> dict:
    """Состав Max Squad для шапки и подвала: люди и агенты из owners.yml."""
    raw = _owners_raw()
    items = []
    for oid, o in (raw.get("owners") or {}).items():
        title = o.get("title", oid)
        parts = [w for w in str(title).replace("(", " ").replace(")", " ").split() if w]
        initials = "".join(w[0] for w in parts[:2]).upper() or "??"
        items.append({
            "id": oid, "title": title, "kind": o.get("kind", ""),
            "note": o.get("note", ""), "initials": initials,
        })
    return {"version": raw.get("version"), "updated": str(raw.get("updated", "")),
            "items": items}


def owner_title(owner_id: str | None) -> str:
    if not owner_id:
        return "—"
    owners = _owners_raw().get("owners", {})
    return owners.get(owner_id, {}).get("title", owner_id)


def _goals_text() -> str:
    raw = _goals_raw()
    lines: list[str] = []
    for gid, g in raw.get("goals", {}).items():
        deadline = g.get("deadline", "")
        lines.append(f"- {gid}: {g.get('title','')} — срок {deadline}, статус {g.get('status','')}")
        done_when = " ".join(str(g.get("done_when", "")).split())
        if done_when:
            lines.append(f"  считается достигнутой: {done_when}")
    return "\n".join(lines)


def _nodes_text() -> str:
    """Сводка по направлениям. Узлы карты целей — это и есть реальные проекты."""
    raw = _goals_raw()
    layers = raw.get("layers", {})
    by_layer: dict[str, list[str]] = {}
    for nid, node in raw.get("nodes", {}).items():
        if node.get("status") not in (None, "active"):
            continue
        outcome = " ".join(str(node.get("outcome", "")).split())
        owner = owner_title(node.get("owner"))
        line = f"  - {nid} · {node.get('title','')} (ведёт: {owner}) — {outcome}"
        by_layer.setdefault(node.get("layer", "—"), []).append(line)
    out: list[str] = []
    for lid, block in by_layer.items():
        out.append(f"  {layers.get(lid, {}).get('title', lid)}:")
        out.extend(block)
    return "\n".join(out)


def _day_text(day: dict) -> str:
    d = day.get("day") or {}
    if not d:
        return "  Дня в календаре нет — плановых задач на сегодня не заведено."
    head = (
        f"  {d.get('date','')} · {d.get('weekday','')} · неделя {d.get('week','')}"
        f" · тема «{d.get('theme','')}» · окно {d.get('window','')}"
    )
    if d.get("day_off"):
        return head + "\n  Выходной."
    lines = [head]
    tasks = day.get("tasks") or []
    if not tasks:
        lines.append("  Задач на день не заведено.")
    for t in tasks:
        mark = "x" if t.get("status") == "done" else " "
        lines.append(
            f"  [{mark}] {t.get('id','')} {t.get('time','')} — {t.get('task','')}"
            f" ({t.get('priority','')}, цель {t.get('goal','')}, узел {t.get('node','')},"
            f" ведёт {owner_title(t.get('owner'))}, {_STATUS_RU.get(t.get('status',''), t.get('status',''))})"
        )
    return "\n".join(lines)


_STAGE_RU = {
    "planning": "планирование", "production": "производство",
    "paused": "пауза", "done": "завершён",
}

# Алгоритм работы одинаков для всех проектов — это конвейер приложения,
# а не свойство проекта, поэтому он текстом здесь, а не колонкой в базе.
_PIPELINE = (
    "  Алгоритм работы: готовый материал агент кладёт в свой outbox → приложение "
    "забирает его в библиотеку и ставит карточкой на экран «Утверждение» → решение "
    "принимает владелец (одобрить / вернуть с комментарием). Публикации без "
    "утверждения не бывает."
)


async def project_block(project_id: str) -> str:
    """Блок ПРОЕКТ: цели, этап, вехи, алгоритм, инструкции, что где лежит
    (Пакет 2 п.B). По правке владельца блок уходит КАЖДОМУ агенту при КАЖДОМ
    обмене — иначе Hermes на пятом сообщении снова не знает, где он.

    Файлы перечисляются именами: содержимого агенты по этому блоку не получают.
    Список нужен, чтобы агент знал, что у проекта есть, и не предлагал собрать
    то, что уже собрано."""
    from . import projects  # локальный импорт: projects читает context, а не наоборот

    p = await projects.get(project_id)
    if p is None:
        return ""
    raw = _goals_raw()
    lines = ["ПРОЕКТ этой ветки:", f"  Название: {p['name']}"]
    if p.get("source") == "canon":
        # Карточка из канона (BRIEF.md): статус, готовность и гейт — как в шапке брифа.
        for label, key in (("Статус", "status_text"), ("Готовность", "readiness"),
                           ("Следующий гейт", "next_gate"), ("Ведёт", "lead_agent"),
                           ("Домен", "domain"), ("Папка в каноне", "folder")):
            if p.get(key):
                lines.append(f"  {label}: {' '.join(str(p[key]).split())}")
    else:
        lines.append(f"  Этап: {_STAGE_RU.get(p.get('stage') or '', p.get('stage') or 'не задан')}")
    if p.get("description"):
        lines.append(f"  Описание: {' '.join(str(p['description']).split())}")
    if p.get("instructions"):
        lines.append("  Инструкции проекта (задал владелец):")
        for ln in str(p["instructions"]).splitlines():
            if ln.strip():
                lines.append(f"    {ln.strip()}")
    node = (raw.get("nodes") or {}).get(p.get("node") or "")
    if node:
        goals = raw.get("goals") or {}
        linked = [g for g in (node.get("contributes_to") or []) if g in goals]
        if linked:
            lines.append("  Ведёт к целям: " + "; ".join(
                f"{g} «{goals[g].get('title','')}»" for g in linked))
        lines.append(
            f"  Узел карты целей: {p['node']} · {node.get('title','')} —"
            f" {' '.join(str(node.get('outcome','')).split())}"
        )
        node_ms = set(node.get("milestones") or [])
        ms = [m for m in (raw.get("milestones") or []) if m.get("id") in node_ms]
        if ms:
            lines.append("  Вехи узла:")
            for m in sorted(ms, key=lambda x: str(x.get("date", ""))):
                done_when = " ".join(str(m.get("done_when", "")).split())
                lines.append(
                    f"    - [{m.get('id','')}] {m.get('date','')} «{m.get('title','')}» — "
                    f"{_STATUS_RU.get(m.get('status',''), m.get('status',''))}"
                    + (f"; считается сделанной: {done_when}" if done_when else "")
                )
    lines.append(_PIPELINE)
    files = await projects.files(project_id)
    if files:
        lines.append("  Что где лежит — файлы проекта в библиотеке приложения:")
        lines += [f"    - {f['title']}" for f in files]
    else:
        lines.append("  Что где лежит: файлов в библиотеке у проекта пока нет.")
    lines.append("КОНЕЦ БЛОКА ПРОЕКТА.")
    return "\n".join(lines)


async def build_context() -> str:
    """Текстовый блок, который подставляется в каждое сообщение чата.

    Порядок блоков — стабильное вперёд, изменчивое в конец (Пакет 2 п.C, кэш
    промпта): цели и направления меняются редко, день календаря — по ходу дня,
    отметка времени — каждую минуту. Провайдерский кэш (DeepSeek и другие)
    работает по совпадению префикса, поэтому время в начале блока обнуляло бы
    кэш всего, что после него."""
    now = dt.datetime.now(KYIV)
    try:
        day = await calendar_io.today()
        day_block = _day_text(day)
    except Exception as exc:  # календарь не должен ронять чат
        day_block = f"  Календарь сейчас недоступен ({type(exc).__name__}). Данных за сегодня нет."

    return "\n".join([
        "КОНТЕКСТ (собран автоматически, владелец его не писал):",
        "",
        "Цели:",
        _goals_text(),
        "",
        "Направления (узлы карты целей — это и есть проекты):",
        _nodes_text(),
        "",
        "План на сегодня — источник calendar/, команда `cal today`:",
        day_block,
        "",
        f"Сейчас {now:%Y-%m-%d %H:%M} ({TIMEZONE}).",
        "КОНЕЦ КОНТЕКСТА.",
    ])
