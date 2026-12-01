#!/usr/bin/env python3
"""Seed demo data: a calendar for the current week into $CALENDAR_DIR (default: ./data/calendar)
and, if $CANON_DIR is empty, the example workspace (agents, projects) from examples/workspace.

All data is synthetic. Run once after `docker compose up`, or any time you want a
fresh demo week:  python3 calendar/demo_seed.py [--force]
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
CAL = Path(os.environ.get("CALENDAR_DIR") or ROOT / "data" / "calendar").resolve()
CANON = Path(os.environ.get("CANON_DIR") or ROOT / "data" / "workspace").resolve()
TZ = ZoneInfo(os.environ.get("TZ") or "UTC")
OWNER = os.environ.get("OWNER_NAME") or "Owner"
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def dump(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=112),
                    encoding="utf-8")


META = {
    "version": 1, "updated": "", "schema": "calendar/v1", "owner": "max",
    "timezone": str(TZ),
    "mode": {"working_days": "пн–сб", "day_off": "sunday", "week_starts": "monday",
             "window": "10:00–18:00", "break": "13:00–14:00", "max_hours_per_day": 8},
    "review": {"when": "понедельник, первый блок",
               "what": "чекпоинт прошлой недели, перенос незакрытого, план следующей"},
    "priorities": {"P0": "Основная. Обязательно сегодня.", "P1": "Основная. Важно.",
                   "P2": "Второстепенная. По возможности.", "BUF": "Буфер на непредвиденное."},
    "status_values": ["planned", "in_progress", "done", "moved", "dropped", "blocked"],
    "rules": ["Основные задачи закрываются первыми.",
              "Агент перед задачей сверяется с днём в календаре и пишет отчёт в тот же день."],
    "see_also": {"goals": "goals.yml", "owners": "owners.yml"},
    "risks": [], "catch_up_rules": [],
}

GOALS = {
    "version": 1, "updated": "", "schema": "calendar/v1", "source": "demo",
    "goals": {"G1": {"title": "Первые 1 000 $ выручки демо-продукта", "type": "once",
                     "metric": "usd_received", "target": 1000, "deadline": "2027-03-31",
                     "done_when": "1 000 $ от первых платящих пользователей",
                     "tracks": ["product", "content", "ops"], "status": "active"}},
    "layers": {"now": {"title": "Сейчас", "goal": "G1", "note": "работа этого месяца"}},
    "nodes": {
        "product": {"title": "Продукт", "layer": "now", "role": "build", "contributes_to": ["G1"],
                    "owner": "max", "outcome": "Работающая версия", "status": "active"},
        "content": {"title": "Контент", "layer": "now", "role": "proof", "contributes_to": ["G1"],
                    "owner": "hermes", "outcome": "Посты и статьи о продукте", "status": "active"},
        "ops": {"title": "Инфраструктура", "layer": "now", "role": "base", "contributes_to": ["G1"],
                "owner": "archie", "outcome": "Сервер, бэкапы, мониторинг", "status": "active"},
    },
    "milestones": [], "gates": [], "parked": [],
    "owners_allowed": ["max", "archie", "hermes", "dsh"],
    "agents": ["archie", "hermes", "dsh"],
}

OWNERS = {
    "version": 1, "updated": "",
    "owners": {
        "max": {"title": OWNER, "kind": "человек", "note": "владелец плана"},
        "archie": {"title": "Арчи", "kind": "агент", "note": "Claude Code на сервере — код и инфраструктура"},
        "hermes": {"title": "Hermes", "kind": "агент", "note": "бригада ботов — контент и исследования"},
        "dsh": {"title": "Миша Deep", "kind": "агент", "note": "DeepSeek Harness — код и анализ"},
    },
    "migration": [],
}

TASKS = [  # (owner, node, accept, priority, hours, text, done_when)
    ("max", "product", None, "P0", 2, "Разобрать отзывы первых пользователей", "Список правок в бэклоге"),
    ("archie", "ops", "max", "P0", 1.5, "Проверить ночной бэкап и восстановление", "Восстановление прошло на копии"),
    ("hermes", "content", "max", "P1", 2, "Черновик поста о запуске", "Черновик в очереди утверждений"),
    ("dsh", "product", "max", "P1", 2, "Ревью модуля уведомлений", "Замечания в отчёте задачи"),
    ("max", "content", None, "P2", 0.5, "Ответить на комментарии", "Нет неотвеченных"),
]


def seed_canon() -> None:
    """Copy examples/workspace into CANON_DIR and make it a git repo (the app reads its HEAD)."""
    src = ROOT / "examples" / "workspace"
    if not src.is_dir():
        return
    if CANON.exists() and any(CANON.iterdir()):
        print(f"{CANON} is not empty; workspace left as is")
        return
    shutil.copytree(src, CANON, dirs_exist_ok=True)
    git = ["git", "-C", str(CANON), "-c", "user.name=demo", "-c", "user.email=demo@example.com"]
    subprocess.run(git[:3] + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "demo workspace"], check=True)
    print(f"demo workspace written to {CANON}")


def main() -> None:
    seed_canon()
    if (CAL / "goals.yml").exists() and "--force" not in sys.argv:
        print(f"{CAL} already has a calendar; use --force to overwrite")
        return
    today = datetime.now(TZ).date()
    monday = today - timedelta(days=today.weekday())
    days = [monday + timedelta(days=i) for i in range(7)]
    stamp = today.isoformat()
    for d in (META, GOALS, OWNERS):
        d["updated"] = stamp
    dump(CAL / "meta.yml", META)
    dump(CAL / "goals.yml", GOALS)
    dump(CAL / "owners.yml", OWNERS)
    dump(CAL / "backlog.yml", {"version": 1, "updated": stamp, "tasks": [], "note": ""})
    dump(CAL / "weeks" / "W01.yml", {
        "id": "W01", "title": "Демо-неделя", "theme": "Запуск демо",
        "start": monday.isoformat(), "end": days[-1].isoformat(), "detail": "exact",
        "intro": "Синтетические данные для знакомства с приложением.",
        "days": [d.isoformat() for d in days], "day_off": [days[-1].isoformat()],
        "checkpoint": {"date": (days[-1] + timedelta(days=1)).isoformat(),
                       "items": ["Демо открыто", "Бэкап проверен"]},
    })
    n = 1
    for d in days:
        off = d.weekday() == 6
        primary, secondary = [], []
        if not off:
            hour = 10.0
            for owner, node, accept, prio, hours, text, done in TASKS:
                t0 = f"{int(hour):02d}:{int(hour % 1 * 60):02d}"
                hour += hours
                t1 = f"{int(hour):02d}:{int(hour % 1 * 60):02d}"
                task = {"id": f"T-{n:04d}", "time": f"{t0}–{t1}", "task": text, "priority": prio,
                        "goal": "G1", "node": node, "owner": owner, "with": [],
                        "done_when": done, "hours": hours, "status": "planned", "fact": None}
                if accept:
                    task["accept"] = accept
                (secondary if prio == "P2" else primary).append(task)
                n += 1
        dump(CAL / "days" / f"{d.isoformat()}.yml", {
            "date": d.isoformat(), "weekday": WEEKDAYS[d.weekday()], "week": "W01",
            "detail": "exact", "status": "planned", "day_off": off,
            "theme": "Выходной" if off else "Демо", "window": "10:00–18:00", "break": "13:00–14:00",
            "hours_planned": 0 if off else sum(t[4] for t in TASKS),
            "primary": primary, "secondary": secondary,
            "fact": {"hours_spent": None, "closed_by": None},
        })
    print(f"demo calendar written to {CAL}: week {monday} … {days[-1]}")


if __name__ == "__main__":
    main()
