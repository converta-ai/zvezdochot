#!/usr/bin/env python3
"""cal — чтение и запись календаря Оркестратора.

Источник правды — файлы в calendar/. Ни БД, ни кеша: команды читают и пишут YAML
напрямую. Зависимость одна — PyYAML. Дата берётся в часовом поясе $TZ (по умолчанию UTC).
Каталог данных — $CALENDAR_DIR (по умолчанию — папка этого файла).

Читающие команды:  today · day · week · next · validate
Пишущие команды:   add · move · drop · report · close-day · review
Каждая пишущая команда делает один коммит по конвенции calendar/README.md.
"""

from __future__ import annotations

import argparse
import os
import json
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

CAL = Path(os.environ.get("CALENDAR_DIR") or Path(__file__).resolve().parent).resolve()
REPO = CAL
TZ = ZoneInfo(os.environ.get("TZ") or "UTC")

# ширина, при которой safe_dump воспроизводит файлы пакета байт в байт
WIDTH = 112

WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
OPEN_STATUSES = {"planned", "in_progress", "blocked"}
CLOSED_STATUSES = {"done", "dropped", "moved"}
ID_RE = re.compile(r"^T-\d{4}$")
W01_START = date(2026, 8, 31)  # понедельник недели W01; горизонт считается от него

EMPTY_FACT = {
    "hours_spent": None,
    "done": [],
    "not_done": [],
    "errors": [],
    "wins": [],
    "notes": None,
    "closed_by": None,
}


class CalError(Exception):
    """Ошибка, которую показываем человеку без трассировки."""


# ---------------------------------------------------------------- чтение файлов


def _load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _dump(path: Path, data, header: str = "") -> None:
    body = yaml.safe_dump(
        data, allow_unicode=True, sort_keys=False, default_flow_style=False, width=WIDTH
    )
    path.write_text(header + body, encoding="utf-8")


def _header(path: Path) -> str:
    """Шапка из комментариев — safe_dump её теряет, поэтому переносим руками."""
    if not path.exists():
        return ""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        if line.startswith("#") or not line.strip():
            out.append(line)
        else:
            break
    return "".join(out)


def today() -> date:
    return datetime.now(TZ).date()


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise CalError(f"не дата: {value} (нужен формат ГГГГ-ММ-ДД)")


def meta():
    return _load(CAL / "meta.yml")


def goals():
    return _load(CAL / "goals.yml")


def owners():
    return _load(CAL / "owners.yml")


def day_path(d: date) -> Path:
    return CAL / "days" / f"{d.isoformat()}.yml"


def load_day(d: date):
    p = day_path(d)
    return _load(p) if p.exists() else None


def all_days():
    """[(date, data)] по всем файлам days/, по возрастанию даты."""
    out = []
    for p in sorted((CAL / "days").glob("*.yml")):
        out.append((date.fromisoformat(p.stem), _load(p)))
    return out


def all_weeks():
    return {w["id"]: w for w in (_load(p) for p in sorted((CAL / "weeks").glob("*.yml")))}


def backlog():
    return _load(CAL / "backlog.yml")


def week_bounds(wid: str):
    """(start, end) недели: из файла, иначе по сетке от W01."""
    weeks = all_weeks()
    w = weeks.get(wid)
    if w and w.get("start") and w.get("end"):
        return date.fromisoformat(w["start"]), date.fromisoformat(w["end"])
    n = int(wid[1:])
    if n == 0:
        return date(2026, 8, 27), date(2026, 8, 30)
    start = W01_START + timedelta(days=7 * (n - 1))
    return start, start + timedelta(days=6)


def week_of(d: date):
    """id недели для даты — по файлам дней, затем по границам, затем по сетке."""
    day = load_day(d)
    if day and day.get("week"):
        return day["week"]
    for wid in all_weeks():
        start, end = week_bounds(wid)
        if start <= d <= end:
            return wid
    if d < W01_START:
        return "W00"
    return f"W{((d - W01_START).days // 7) + 1:02d}"


def iter_tasks(day):
    for group in ("primary", "secondary"):
        for idx, task in enumerate(day.get(group) or []):
            yield group, idx, task


def find_task(tid: str):
    """(date, day, group, idx, task) по стабильному id."""
    for d, day in all_days():
        for group, idx, task in iter_tasks(day):
            if task.get("id") == tid:
                return d, day, group, idx, task
    raise CalError(f"задача {tid} не найдена в days/")


def next_id() -> str:
    """Счётчик: максимальный существующий id + 1, включая backlog."""
    nums = [0]
    for _, day in all_days():
        for _, _, task in iter_tasks(day):
            if ID_RE.match(str(task.get("id", ""))):
                nums.append(int(task["id"][2:]))
    for task in backlog().get("tasks") or []:
        if ID_RE.match(str(task.get("id", ""))):
            nums.append(int(task["id"][2:]))
    return f"T-{max(nums) + 1:04d}"


def agents() -> set:
    return set(goals().get("agents") or [])


def insert_after(d: dict, after: str, key: str, value) -> dict:
    """Вставить ключ сразу после указанного, сохранив порядок остальных."""
    out = {}
    for k, v in d.items():
        out[k] = v
        if k == after:
            out[key] = value
    if key not in out:
        out[key] = value
    return out


# ------------------------------------------------------------------------ git


def git(*args, check=True):
    return subprocess.run(
        ["git", "-C", str(REPO), *args], capture_output=True, text=True, check=check
    )


def commit(paths, message: str, do_commit: bool) -> None:
    rel = [str(Path(p).relative_to(REPO)) for p in paths]
    if not do_commit or git("rev-parse", "--is-inside-work-tree", check=False).returncode != 0:
        print(f"[--no-commit] изменено: {', '.join(rel)}")
        return
    git("add", *rel)
    res = git("commit", "-m", message, check=False)
    if res.returncode != 0:
        raise CalError(f"коммит не прошёл:\n{res.stdout}{res.stderr}")
    print(f"коммит: {message}")


class Guard:
    """Откат файлов, если после правки календарь перестал проходить validate."""

    def __init__(self, paths):
        self.paths = [Path(p) for p in paths]
        self.saved = {p: (p.read_text(encoding="utf-8") if p.exists() else None) for p in self.paths}

    def rollback(self):
        for p, text in self.saved.items():
            if text is None:
                p.unlink(missing_ok=True)
            else:
                p.write_text(text, encoding="utf-8")


def guarded_commit(guard: Guard, paths, message: str, do_commit: bool) -> None:
    errors = validate_all()
    if errors:
        guard.rollback()
        print("правка откачена — календарь не прошёл проверку:", file=sys.stderr)
        for e in errors:
            print(f"  ✗ {e}", file=sys.stderr)
        raise SystemExit(1)
    commit(paths, message, do_commit)


# -------------------------------------------------------------------- проверка


def validate_all():
    """Инварианты из calendar/README.md. Возвращает список нарушений."""
    errors = []
    m = meta()
    g = goals()
    o = owners()

    known_owners = set(o.get("owners") or {})
    known_agents = set(g.get("agents") or [])
    known_nodes = set(g.get("nodes") or {})
    known_goals = set(g.get("goals") or {})
    known_status = set(m.get("status_values") or [])
    known_priority = set(m.get("priorities") or {})
    max_hours = float(m.get("mode", {}).get("max_hours_per_day") or 8)

    weeks = all_weeks()
    seen_ids = {}

    # задачи, запертые гейтом: узел из parked, гейт которого не пройден
    gate_outcome = {gt["id"]: gt.get("outcome") for gt in (g.get("gates") or [])}
    parked_nodes = {}
    for item in g.get("parked") or []:
        nodes = item.get("nodes") or ([item["node"]] if item.get("node") else [])
        gate = item.get("until")
        for node in nodes:
            parked_nodes[node] = (item["id"], gate)

    for d, day in all_days():
        f = f"days/{d.isoformat()}.yml"

        if day.get("date") != d.isoformat():
            errors.append(f"{f}: поле date={day.get('date')} не совпадает с именем файла")
        if day.get("weekday") != WEEKDAYS[d.weekday()]:
            errors.append(f"{f}: weekday={day.get('weekday')}, а {d.isoformat()} — {WEEKDAYS[d.weekday()]}")
        if day.get("week") and day["week"] not in weeks:
            errors.append(f"{f}: неизвестная неделя {day['week']}")

        tasks = list(iter_tasks(day))
        is_sunday = d.weekday() == 6

        if is_sunday and not day.get("day_off"):
            errors.append(f"{f}: воскресенье без day_off: true")
        if is_sunday and tasks:
            errors.append(f"{f}: задачи в воскресенье ({len(tasks)} шт.) — воскресенье выходной")
        if day.get("day_off") and tasks:
            errors.append(f"{f}: day_off: true, но задач {len(tasks)}")

        hours_primary = 0.0
        for group, _, t in tasks:
            tid = t.get("id")
            if not ID_RE.match(str(tid or "")):
                errors.append(f"{f}: id «{tid}» не в формате T-NNNN")
            elif tid in seen_ids:
                errors.append(f"{f}: дубль id {tid} (уже в {seen_ids[tid]})")
            else:
                seen_ids[tid] = f

            owner = t.get("owner")
            if not owner:
                errors.append(f"{f}: {tid} без owner")
            elif owner not in known_owners:
                errors.append(f"{f}: {tid} — неизвестный owner «{owner}»")
            for w in t.get("with") or []:
                if w not in known_owners:
                    errors.append(f"{f}: {tid} — неизвестный участник with «{w}»")
            accept = t.get("accept")
            if accept and accept not in known_owners:
                errors.append(f"{f}: {tid} — неизвестный accept «{accept}»")
            if owner in known_agents and not accept:
                errors.append(f"{f}: {tid} — owner {owner} агент, а accept не указан")

            if t.get("goal") not in known_goals:
                errors.append(f"{f}: {tid} — неизвестная цель «{t.get('goal')}»")
            node = t.get("node")
            if node not in known_nodes:
                errors.append(f"{f}: {tid} — неизвестный узел «{node}»")
            elif node in parked_nodes:
                pid, gate = parked_nodes[node]
                if gate_outcome.get(gate) != "go":
                    errors.append(
                        f"{f}: {tid} — направление {pid} заперто до гейта {gate}, гейт не пройден"
                    )

            if t.get("priority") not in known_priority:
                errors.append(f"{f}: {tid} — неизвестный приоритет «{t.get('priority')}»")
            if t.get("status") not in known_status:
                errors.append(f"{f}: {tid} — неизвестный статус «{t.get('status')}»")

            if group == "primary":
                try:
                    hours_primary += float(t.get("hours") or 0)
                except (TypeError, ValueError):
                    errors.append(f"{f}: {tid} — hours не число: {t.get('hours')!r}")

        if hours_primary > max_hours:
            errors.append(
                f"{f}: сумма hours в primary {hours_primary:g} ч больше max_hours_per_day {max_hours:g} ч"
            )

        fact = day.get("fact") or {}
        if day.get("status") == "closed" and (
            fact.get("hours_spent") is None or not fact.get("closed_by")
        ):
            errors.append(f"{f}: статус closed, а факт дня не записан (hours_spent/closed_by пусты)")

    for task in backlog().get("tasks") or []:
        tid = task.get("id")
        if tid in seen_ids:
            errors.append(f"backlog.yml: дубль id {tid} (есть в {seen_ids[tid]})")

    for wid, w in weeks.items():
        for ds in w.get("days") or []:
            if not day_path(date.fromisoformat(ds)).exists():
                errors.append(f"weeks/{wid}.yml: в списке дней есть {ds}, а файла дня нет")

    return errors


# -------------------------------------------------------------------- рендеринг


def task_view(task, group, owner_filter=None):
    view = {k: task.get(k) for k in
            ("id", "time", "task", "priority", "goal", "node", "owner", "with",
             "accept", "done_when", "hours", "status", "fact")}
    view["group"] = group
    if owner_filter:
        view["role"] = "own" if task.get("owner") == owner_filter else "helper"
    return view


def day_object(d: date, day, owner_filter=None):
    tasks = []
    for group, _, t in iter_tasks(day):
        if owner_filter and not (
            t.get("owner") == owner_filter or owner_filter in (t.get("with") or [])
        ):
            continue
        tasks.append(task_view(t, group, owner_filter))
    return {
        "day": {
            "date": day.get("date"),
            "weekday": day.get("weekday"),
            "week": day.get("week"),
            "theme": day.get("theme"),
            "window": day.get("window"),
            "break": day.get("break"),
            "hours_planned": day.get("hours_planned"),
            "status": day.get("status"),
            "day_off": bool(day.get("day_off")),
        },
        "owner": owner_filter,
        "tasks": tasks,
        "fact": day.get("fact"),
    }


def render_task(t, owner_filter=None):
    box = "x" if t.get("status") == "done" else " "
    head = f"- [{box}] {t.get('id')}"
    bits = [b for b in (t.get("time"), t.get("priority")) if b]
    people = t.get("owner") or "—"
    if t.get("with"):
        people += " + " + ", ".join(t["with"])
    bits.append(people)
    if t.get("accept"):
        bits.append(f"приёмка {t['accept']}")
    if owner_filter:
        bits.append("своя" if t.get("owner") == owner_filter else "в помощь")
    if t.get("status") and t.get("status") != "planned":
        bits.append(t["status"])
    lines = [f"{head} · {' · '.join(bits)}", f"      {t.get('task')}"]
    if t.get("done_when"):
        lines.append(f"      готово, когда: {t['done_when']}")
    if t.get("fact"):
        lines.append(f"      факт: {t['fact']}")
    return "\n".join(lines)


def render_day(d: date, day, owner_filter=None):
    out = []
    title = f"# {d.isoformat()} · {day.get('weekday')} · {day.get('week')} — {day.get('theme')}"
    out.append(title)

    if day.get("day_off"):
        out.append("")
        out.append("Выходной. Задач нет.")
        return "\n".join(out)

    line = []
    if day.get("window"):
        line.append(f"окно {day['window']}")
    if day.get("break"):
        line.append(f"перерыв {day['break']}")
    if day.get("hours_planned") is not None:
        line.append(f"план {day['hours_planned']:g} ч")
    line.append(f"статус {day.get('status')}")
    out.append(" · ".join(line))
    if owner_filter:
        out.append(f"Фильтр: {owner_filter} (свои задачи и участие)")

    for group, caption in (("primary", "Основные"), ("secondary", "Второстепенные")):
        items = []
        for grp, _, t in iter_tasks(day):
            if grp != group:
                continue
            if owner_filter and not (
                t.get("owner") == owner_filter or owner_filter in (t.get("with") or [])
            ):
                continue
            items.append(render_task(t, owner_filter))
        out.append("")
        out.append(f"## {caption}")
        out.extend(items if items else ["(пусто)"])

    fact = day.get("fact") or {}
    if fact.get("hours_spent") is not None or fact.get("done") or fact.get("not_done"):
        out.append("")
        out.append("## Факт дня")
        if fact.get("hours_spent") is not None:
            out.append(f"- часов: {fact['hours_spent']:g}")
        if fact.get("done"):
            out.append(f"- сделано: {', '.join(fact['done'])}")
        for nd in fact.get("not_done") or []:
            tail = f" → {nd.get('to')}" if nd.get("to") else ""
            out.append(f"- не сделано: {nd.get('task')} — {nd.get('why')} ({nd.get('action')}{tail})")
        for er in fact.get("errors") or []:
            out.append(f"- ошибка: {er.get('task')} — {er.get('what')} / {er.get('fix')}")
        for wn in fact.get("wins") or []:
            out.append(f"- получилось: {wn}")
        if fact.get("closed_by"):
            out.append(f"- закрыл: {fact['closed_by']}")
    return "\n".join(out)


def render_week_stub(d: date, wid: str):
    """Дата вне горизонта — показываем цель недели, а не пустоту."""
    w = all_weeks().get(wid)
    out = [f"# {d.isoformat()} · {WEEKDAYS[d.weekday()]} · {wid} — дня в календаре ещё нет"]
    if not w:
        out.append("")
        out.append("Недели с таким id тоже нет — дата вне горизонта плана.")
        return "\n".join(out)
    start, end = week_bounds(wid)
    out.append("")
    out.append(f"## {wid} · {w.get('title')} — {w.get('theme')}")
    out.append(f"даты: {w.get('dates_human') or f'{start.isoformat()} … {end.isoformat()}'}")
    if w.get("intro"):
        out.append("")
        out.append(w["intro"])
    if w.get("must"):
        out.append(f"обязательно: {w['must']}")
    if w.get("kpi"):
        out.append(f"KPI: {w['kpi']}")
    cp = w.get("checkpoint") or {}
    if cp.get("items"):
        out.append("")
        out.append(f"Чекпоинт {cp.get('date', '')}:")
        for item in cp["items"]:
            out.append(f"- {item}")
    out.append("")
    if d < start:
        out.append(f"План начинается {start.isoformat()}.")
    else:
        out.append(w.get("note") or "Дни раскладываются на еженедельном пересмотре в понедельник.")
    return "\n".join(out)


def open_tails(before: date):
    """Незакрытые задачи прошедших дней — хвосты."""
    tails = []
    for d, day in all_days():
        if d >= before:
            continue
        for group, _, t in iter_tasks(day):
            if t.get("status") in OPEN_STATUSES:
                tails.append((d, group, t))
    return tails


# ------------------------------------------------------------------- команды


def cmd_day(args, d: date):
    day = load_day(d)
    owner_filter = getattr(args, "owner", None)
    if owner_filter and owner_filter not in (owners().get("owners") or {}):
        raise CalError(f"неизвестный исполнитель «{owner_filter}»")

    if day is None:
        wid = week_of(d)
        if args.json:
            w = all_weeks().get(wid, {})
            print(json.dumps(
                {"day": None, "date": d.isoformat(), "week": wid, "week_plan": w,
                 "note": "дня в календаре нет, детализация недели ещё не разложена"},
                ensure_ascii=False, indent=2))
        else:
            print(render_week_stub(d, wid))
        return 0

    if args.json:
        print(json.dumps(day_object(d, day, owner_filter), ensure_ascii=False, indent=2))
    else:
        print(render_day(d, day, owner_filter))
    return 0


def cmd_week(args):
    wid = args.week or week_of(today())
    weeks = all_weeks()
    if wid not in weeks:
        raise CalError(f"недели {wid} нет в calendar/weeks/")
    w = weeks[wid]
    start, end = week_bounds(wid)

    days = []
    for ds in (w.get("days") or []):
        d = date.fromisoformat(ds)
        day = load_day(d)
        if not day:
            continue
        tasks = [t for _, _, t in iter_tasks(day)]
        prim = [t for g, _, t in iter_tasks(day) if g == "primary"]
        days.append({
            "date": ds,
            "weekday": day.get("weekday"),
            "theme": day.get("theme"),
            "day_off": bool(day.get("day_off")),
            "hours_planned": day.get("hours_planned"),
            "status": day.get("status"),
            "primary_total": len(prim),
            "primary_done": len([t for t in prim if t.get("status") == "done"]),
            "tasks_total": len(tasks),
        })

    tails = [{"id": t.get("id"), "date": d.isoformat(), "group": g,
              "priority": t.get("priority"), "owner": t.get("owner"),
              "status": t.get("status"), "task": t.get("task")}
             for d, g, t in open_tails(min(today(), start))]

    if args.json:
        print(json.dumps({"week": w, "start": start.isoformat(), "end": end.isoformat(),
                          "days": days, "tails": tails}, ensure_ascii=False, indent=2))
        return 0

    out = [f"# {wid} · {w.get('title')} — {w.get('theme')}",
           f"{start.isoformat()} … {end.isoformat()} · detail: {w.get('detail')}"]
    if w.get("intro"):
        out += ["", w["intro"]]
    if w.get("must"):
        out += ["", f"Обязательно: {w['must']}"]
    if w.get("kpi"):
        out.append(f"KPI: {w['kpi']}")

    out += ["", "## Дни"]
    if days:
        for x in days:
            if x["day_off"]:
                out.append(f"- {x['date']} {x['weekday']} · выходной")
            else:
                out.append(
                    f"- {x['date']} {x['weekday']} · {x['theme']} · "
                    f"{(x['hours_planned'] or 0):g} ч · основных закрыто {x['primary_done']}/{x['primary_total']}"
                )
    else:
        out.append("(дни не разложены — detail: block, раскладка на пересмотре в понедельник)")

    cp = w.get("checkpoint") or {}
    if cp:
        out += ["", f"## Чекпоинт {cp.get('date', '')}"]
        for item in cp.get("items") or []:
            out.append(f"- {item}")
        if cp.get("note"):
            out.append(f"({cp['note']})")
        if cp.get("outcome"):
            out.append(f"итог: {json.dumps(cp['outcome'], ensure_ascii=False)}")

    out += ["", "## Незакрытые хвосты"]
    if tails:
        for t in tails:
            out.append(f"- {t['id']} ({t['date']}, {t['priority']}, {t['owner']}) — {t['task']}")
    else:
        out.append("(нет)")
    print("\n".join(out))
    return 0


def cmd_next(args):
    owner = args.owner
    if owner not in (owners().get("owners") or {}):
        raise CalError(f"неизвестный исполнитель «{owner}»")
    start = today()
    for d, day in all_days():
        if d < start:
            continue
        for group, _, t in iter_tasks(day):
            if group != "primary":
                continue
            if t.get("owner") == owner and t.get("status") in OPEN_STATUSES:
                if args.json:
                    print(json.dumps({"date": d.isoformat(), **task_view(t, group, owner)},
                                     ensure_ascii=False, indent=2))
                else:
                    print(f"{d.isoformat()} · {day.get('weekday')} · {day.get('week')}")
                    print(render_task(t, owner))
                return 0
    print(f"незакрытых основных задач для {owner} в горизонте нет")
    return 0


def cmd_validate(args):
    errors = validate_all()
    days = all_days()
    tasks = sum(len(list(iter_tasks(day))) for _, day in days)
    if args.json:
        print(json.dumps({"ok": not errors, "days": len(days), "tasks": tasks,
                          "errors": errors}, ensure_ascii=False, indent=2))
        return 1 if errors else 0
    if errors:
        print(f"cal validate: нарушений {len(errors)}")
        for e in errors:
            print(f"  ✗ {e}")
        return 1
    print(f"cal validate: ok — дней {len(days)}, задач {tasks}, нарушений нет")
    return 0


def cmd_add(args):
    d = parse_date(args.day)
    day = load_day(d)
    if day is None:
        raise CalError(f"дня {d.isoformat()} нет в calendar/days/")
    if day.get("day_off"):
        raise CalError(f"{d.isoformat()} — выходной, задачи туда не ставим")
    if args.owner in agents() and not args.accept:
        raise CalError(f"owner {args.owner} — агент, нужен --accept")

    tid = next_id()
    task = {
        "id": tid,
        "time": args.time,
        "task": args.task,
        "priority": args.priority,
        "goal": args.goal,
        "node": args.node,
        "owner": args.owner,
        "with": args.with_ or [],
        "done_when": args.done_when,
        "hours": args.hours,
        "status": "planned",
        "fact": None,
    }
    if args.accept:
        task = insert_after(task, "with", "accept", args.accept)

    day.setdefault(args.group, [])
    if day[args.group] is None:
        day[args.group] = []
    day[args.group].append(task)

    p = day_path(d)
    guard = Guard([p])
    _dump(p, day)
    guarded_commit(guard, [p], f"cal({d.isoformat()}): add {tid} ({args.group})", not args.no_commit)
    print(f"{tid} добавлена в {d.isoformat()} / {args.group}")
    return 0


def cmd_move(args):
    src_date, src_day, group, idx, task = find_task(args.id)
    dst_date = parse_date(args.to)
    if dst_date == src_date:
        raise CalError("задача уже в этом дне")
    dst_day = load_day(dst_date)
    if dst_day is None:
        raise CalError(f"дня {dst_date.isoformat()} нет в calendar/days/")
    if dst_day.get("day_off"):
        raise CalError(f"{dst_date.isoformat()} — выходной, перенос туда запрещён")

    src_day[group].pop(idx)
    moved = insert_after(dict(task), "id", "moved_from", src_date.isoformat())
    if dst_day.get(group) is None:
        dst_day[group] = []
    dst_day[group].append(moved)

    fact = src_day.setdefault("fact", dict(EMPTY_FACT))
    if fact.get("not_done") is None:
        fact["not_done"] = []
    fact["not_done"].append({
        "task": args.id, "why": args.reason, "action": "moved", "to": dst_date.isoformat()
    })

    ps, pd = day_path(src_date), day_path(dst_date)
    guard = Guard([ps, pd])
    _dump(ps, src_day)
    _dump(pd, dst_day)
    guarded_commit(guard, [ps, pd],
                   f"cal({src_date.isoformat()}): move {args.id} -> {dst_date.strftime('%m-%d')}",
                   not args.no_commit)
    print(f"{args.id}: {src_date.isoformat()} → {dst_date.isoformat()} (id не менялся)")
    return 0


def cmd_drop(args):
    src_date, src_day, group, idx, task = find_task(args.id)
    src_day[group].pop(idx)

    dropped = dict(task)
    dropped["status"] = "dropped"
    dropped = insert_after(dropped, "id", "dropped_from", src_date.isoformat())
    dropped["dropped_reason"] = args.reason
    dropped["dropped_at"] = today().isoformat()

    bl = backlog()
    if bl.get("tasks") is None:
        bl["tasks"] = []
    bl["tasks"].append(dropped)
    bl["updated"] = today().isoformat()

    fact = src_day.setdefault("fact", dict(EMPTY_FACT))
    if fact.get("not_done") is None:
        fact["not_done"] = []
    fact["not_done"].append({"task": args.id, "why": args.reason, "action": "dropped"})

    ps, pb = day_path(src_date), CAL / "backlog.yml"
    guard = Guard([ps, pb])
    _dump(ps, src_day)
    _dump(pb, bl, header=_header(pb))
    guarded_commit(guard, [ps, pb], f"cal({src_date.isoformat()}): drop {args.id}",
                   not args.no_commit)
    print(f"{args.id} снята в backlog.yml (status: dropped)")
    return 0


def cmd_report(args):
    d, day, group, idx, task = find_task(args.id)
    if args.status not in set(meta().get("status_values") or []):
        raise CalError(f"неизвестный статус «{args.status}»")

    task["status"] = args.status
    task["fact"] = args.note
    day[group][idx] = task

    fact = day.setdefault("fact", dict(EMPTY_FACT))
    for key in ("done", "not_done", "errors", "wins"):
        if fact.get(key) is None:
            fact[key] = []
    fact["not_done"] = [x for x in fact["not_done"] if x.get("task") != args.id]
    if args.status == "done":
        if args.id not in fact["done"]:
            fact["done"].append(args.id)
    else:
        fact["done"] = [x for x in fact["done"] if x != args.id]
        fact["not_done"].append({"task": args.id, "why": args.note, "action": args.status})

    p = day_path(d)
    guard = Guard([p])
    _dump(p, day)
    guarded_commit(guard, [p], f"cal({d.isoformat()}): report {args.id} {args.status}",
                   not args.no_commit)
    print(f"{args.id}: {args.status} — записано в факт {d.isoformat()}")
    return 0


def cmd_close_day(args):
    d = parse_date(args.date) if args.date else today()
    day = load_day(d)
    if day is None:
        raise CalError(f"дня {d.isoformat()} нет в calendar/days/")

    fact = day.setdefault("fact", dict(EMPTY_FACT))
    for key in ("done", "not_done", "errors", "wins"):
        if fact.get(key) is None:
            fact[key] = []

    explained = {x.get("task") for x in fact["not_done"]}
    missing = []
    for group, _, t in iter_tasks(day):
        if t.get("status") in OPEN_STATUSES and t.get("id") not in explained and not t.get("fact"):
            missing.append(t)
    if missing:
        print(f"день {d.isoformat()} не закрыт: у {len(missing)} незакрытых задач нет причины",
              file=sys.stderr)
        for t in missing:
            print(f"  ✗ {t.get('id')} ({t.get('priority')}, {t.get('owner')}) — {t.get('task')}",
                  file=sys.stderr)
        print("  → cal report <id> --status blocked --note \"...\"  или  cal move <id> --to <дата> --reason \"...\"",
              file=sys.stderr)
        return 1

    for group, _, t in iter_tasks(day):
        if t.get("status") == "done" and t.get("id") not in fact["done"]:
            fact["done"].append(t["id"])
    fact["hours_spent"] = args.hours
    fact["closed_by"] = args.by
    if args.notes:
        fact["notes"] = args.notes
    day["status"] = "closed"

    p = day_path(d)
    guard = Guard([p])
    _dump(p, day)
    guarded_commit(guard, [p], f"cal({d.isoformat()}): fact", not args.no_commit)
    print(f"день {d.isoformat()} закрыт: {args.hours:g} ч, сделано {len(fact['done'])}, "
          f"не сделано {len(fact['not_done'])}")
    return 0


def _day_skeleton(d: date, wid: str, theme: str, m):
    mode = m.get("mode") or {}
    if d.weekday() == 6:
        return {
            "date": d.isoformat(), "weekday": WEEKDAYS[d.weekday()], "week": wid,
            "detail": "exact", "status": "planned", "day_off": True,
            "theme": "Выходной — без задач и без экрана", "hours_planned": 0,
            "primary": [], "secondary": [], "fact": dict(EMPTY_FACT),
        }
    return {
        "date": d.isoformat(), "weekday": WEEKDAYS[d.weekday()], "week": wid,
        "detail": "exact", "status": "planned", "day_off": False, "theme": theme,
        "window": mode.get("window"), "break": mode.get("break"), "hours_planned": 0,
        "primary": [], "secondary": [], "fact": dict(EMPTY_FACT),
    }


def cmd_review(args):
    wid = args.week
    weeks = all_weeks()
    if wid not in weeks:
        raise CalError(f"недели {wid} нет в calendar/weeks/")
    w = weeks[wid]
    m = meta()

    nxt = f"W{int(wid[1:]) + 1:02d}"
    if nxt not in weeks:
        raise CalError(f"следующей недели {nxt} нет — раскладывать некуда")
    nstart, nend = week_bounds(nxt)
    monday = nstart if nstart.weekday() == 0 else nstart - timedelta(days=nstart.weekday())

    touched, moved, dropped = set(), [], []

    # 1. незакрытое: P2 снимаются, P0/P1 переезжают в первый рабочий день следующей недели
    for ds in (w.get("days") or []):
        d = date.fromisoformat(ds)
        day = load_day(d)
        if not day:
            continue
        changed = False
        for group in ("primary", "secondary"):
            keep = []
            for t in (day.get(group) or []):
                if t.get("status") not in OPEN_STATUSES:
                    keep.append(t)
                    continue
                fact = day.setdefault("fact", dict(EMPTY_FACT))
                if fact.get("not_done") is None:
                    fact["not_done"] = []
                if t.get("priority") == "P2":
                    dr = insert_after(dict(t), "id", "dropped_from", ds)
                    dr["status"] = "dropped"
                    dr["dropped_reason"] = f"пересмотр {wid}: P2 снимается"
                    dr["dropped_at"] = today().isoformat()
                    dropped.append(dr)
                    fact["not_done"].append({"task": t["id"],
                                             "why": f"пересмотр {wid}: P2 снята",
                                             "action": "dropped"})
                else:
                    moved.append((ds, insert_after(dict(t), "id", "moved_from", ds), group))
                    fact["not_done"].append({"task": t["id"],
                                             "why": f"пересмотр {wid}: перенос в {nxt}",
                                             "action": "moved", "to": monday.isoformat()})
                changed = True
            day[group] = keep
        if changed:
            _dump(day_path(d), day)
            touched.add(day_path(d))

    # 2. следующая неделя: развернуть из detail: block в дни
    nw = weeks[nxt]
    created = []
    dates = [nstart + timedelta(days=i) for i in range((nend - nstart).days + 1)]
    for d in dates:
        if not day_path(d).exists():
            _dump(day_path(d), _day_skeleton(d, nxt, nw.get("theme") or nw.get("title") or "", m))
            created.append(d.isoformat())
        touched.add(day_path(d))
    nw["start"], nw["end"] = nstart.isoformat(), nend.isoformat()
    nw["detail"] = "exact"
    nw["days"] = [d.isoformat() for d in dates]
    nw["day_off"] = [d.isoformat() for d in dates if d.weekday() == 6]

    # 3. перенос незакрытого в понедельник следующей недели
    if moved:
        mday = load_day(monday)
        for _, t, group in moved:
            if mday.get(group) is None:
                mday[group] = []
            mday[group].append(t)
        _dump(day_path(monday), mday)
        touched.add(day_path(monday))

    if dropped:
        bl = backlog()
        if bl.get("tasks") is None:
            bl["tasks"] = []
        bl["tasks"].extend(dropped)
        bl["updated"] = today().isoformat()
        _dump(CAL / "backlog.yml", bl, header=_header(CAL / "backlog.yml"))
        touched.add(CAL / "backlog.yml")

    # 4. итог чекпоинта
    cp = w.get("checkpoint") or {"date": monday.isoformat(), "items": []}
    cp["outcome"] = {
        "reviewed_at": today().isoformat(),
        "by": args.by,
        "moved": [t["id"] for _, t, _ in moved],
        "dropped": [t["id"] for t in dropped],
        "moved_to": monday.isoformat(),
        "note": args.note,
    }
    w["checkpoint"] = cp
    w["status"] = "reviewed"
    _dump(CAL / "weeks" / f"{wid}.yml", w)
    _dump(CAL / "weeks" / f"{nxt}.yml", nw)
    touched.add(CAL / "weeks" / f"{wid}.yml")
    touched.add(CAL / "weeks" / f"{nxt}.yml")

    paths = sorted(touched)
    guard = Guard(paths)   # снимок уже после правок — откат только по validate ниже
    errors = validate_all()
    if errors:
        print("пересмотр не записан — календарь не прошёл проверку:", file=sys.stderr)
        for e in errors:
            print(f"  ✗ {e}", file=sys.stderr)
        return 1
    commit(paths, f"cal({wid}): review", not args.no_commit)
    print(f"{wid} закрыта: перенесено {len(moved)} в {monday.isoformat()}, снято {len(dropped)}; "
          f"{nxt} развёрнута ({len(created)} новых дней)")
    return 0


# ---------------------------------------------------------------------- CLI


def build_parser():
    p = argparse.ArgumentParser(prog="cal", description="календарь Оркестратора (calendar/)")
    p.add_argument("--no-commit", action="store_true", help="не коммитить правку")
    sub = p.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("today", help="день сегодня")
    t.add_argument("--owner", help="только задачи этого исполнителя (owner или with)")
    t.add_argument("--json", action="store_true")

    d = sub.add_parser("day", help="произвольный день")
    d.add_argument("date")
    d.add_argument("--owner")
    d.add_argument("--json", action="store_true")

    w = sub.add_parser("week", help="неделя")
    w.add_argument("week", nargs="?", help="Wnn, по умолчанию текущая")
    w.add_argument("--json", action="store_true")

    n = sub.add_parser("next", help="ближайшая незакрытая основная задача исполнителя")
    n.add_argument("--owner", required=True)
    n.add_argument("--json", action="store_true")

    v = sub.add_parser("validate", help="проверка инвариантов")
    v.add_argument("--json", action="store_true")

    a = sub.add_parser("add", help="новая задача")
    a.add_argument("--day", required=True)
    a.add_argument("--group", choices=["primary", "secondary"], required=True)
    a.add_argument("--task", required=True)
    a.add_argument("--owner", required=True)
    a.add_argument("--goal", required=True)
    a.add_argument("--node", required=True)
    a.add_argument("--time", default=None)
    a.add_argument("--priority", default="P1")
    a.add_argument("--with", dest="with_", action="append", default=[])
    a.add_argument("--accept", default=None)
    a.add_argument("--done-when", dest="done_when", default=None)
    a.add_argument("--hours", type=float, default=1.0)

    m = sub.add_parser("move", help="перенести задачу в другой день")
    m.add_argument("id")
    m.add_argument("--to", required=True)
    m.add_argument("--reason", required=True)

    dr = sub.add_parser("drop", help="снять задачу в backlog")
    dr.add_argument("id")
    dr.add_argument("--reason", required=True)

    r = sub.add_parser("report", help="отчитаться по задаче")
    r.add_argument("id")
    r.add_argument("--status", required=True)
    r.add_argument("--note", required=True)

    c = sub.add_parser("close-day", help="закрыть день фактом")
    c.add_argument("date", nargs="?")
    c.add_argument("--hours", type=float, required=True)
    c.add_argument("--by", default="archie")
    c.add_argument("--notes", default=None)

    rv = sub.add_parser("review", help="закрыть неделю и развернуть следующую")
    rv.add_argument("week")
    rv.add_argument("--by", default="archie")
    rv.add_argument("--note", default=None)

    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "today":
            return cmd_day(args, today())
        if args.cmd == "day":
            return cmd_day(args, parse_date(args.date))
        if args.cmd == "week":
            return cmd_week(args)
        if args.cmd == "next":
            return cmd_next(args)
        if args.cmd == "validate":
            return cmd_validate(args)
        if args.cmd == "add":
            return cmd_add(args)
        if args.cmd == "move":
            return cmd_move(args)
        if args.cmd == "drop":
            return cmd_drop(args)
        if args.cmd == "report":
            return cmd_report(args)
        if args.cmd == "close-day":
            return cmd_close_day(args)
        if args.cmd == "review":
            return cmd_review(args)
    except CalError as e:
        print(f"cal: {e}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
