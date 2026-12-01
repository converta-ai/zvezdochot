"""Канон — read-only клон репозитория-канона в CANON_DIR (решение владельца 07.09.2026).

Приложение не хранит своих карточек проектов и агентов — оно собирает их из канона:
  * проекты — Projects/<имя>/BRIEF.md с YAML-шапкой (поле project:) и первым
    абзацем раздела «## 1. Зачем проект». BRIEF.md без шапки (например, ссылка на
    общий бриф другого проекта) отдельной карточки не даёт, папки без BRIEF.md не попадают;
  * агенты — строки таблицы Agents/ROSTER.md (роль, обёртка, задачи) плюс
    Agents/CHARACTERS.md по роли (имя, прозвище, легенда, изюминка). У Арчи
    персонажа в CHARACTERS нет — его карточка по ROSTER.

Пересборка — когда сменился коммит канона (git pull снаружи или кнопкой «Обновить
из канона», которая делает pull сама) и на старте приложения. Ручного редактирования
карточек в приложении нет: правится канон, потом pull.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import time
from pathlib import Path

from . import db
from .config import CANON_DIR, CANON_PULL_TIMEOUT_S

log = logging.getLogger("orchestrator.canon")

# Роль в ROSTER → id профиля Hermes (решение владельца 06.09: id ботов одинаковые
# везде — обёртка, ключ LiteLLM, календарь, звёзды). Новая роль в ROSTER без
# профиля получит id из транслитерации и честное «профиль не заведён».
ROLE_PROFILES = {
    "Бригадир": "hermes-dimon",
    "Копирайтер-редактор": "hermes-copywriter",
    "Исследователь": "hermes-researcher",
    "SMM": "hermes-smm",
    "Монтажёр": "hermes-editor",
    "Верстальщик": "hermes-layout",
    "Маркетолог": "hermes-marketer",
    "Бухгалтер": "hermes-accountant",
}

# Папка роли в каноне (Agents/Hermes/<папка>/): профиль PROFILE.md и портрет
# avatar.png (решение владельца 08.09: аватарки берутся оттуда по обёртке и роли;
# у Арчи и Миши Deep файла нет — инициалы).
ROLE_DIRS = {
    "hermes-dimon": "Dimon", "hermes-copywriter": "Copywriter",
    "hermes-researcher": "Researcher", "hermes-smm": "SMM", "hermes-editor": "Editor-Video",
    "hermes-layout": "Layout", "hermes-marketer": "Marketing", "hermes-accountant": "Accounting",
}
AVATAR_NAME = "avatar.png"
# Папки Арчи и Миши — не под Agents/Hermes. Имя папки Арчи с кириллицей и скобками — это путь
# на диске, в URL он не попадает (/api/agents/<id>/avatar), кодировать нечего.
AGENT_DIRS = {"orchestrator": ("Archi(Оркестратор)",), "dsh": ("Harness",)}


def avatar_path(agent_id: str, wrapper: str) -> Path | None:
    """Файл портрета в клоне канона, если он есть; иначе None (инициалы)."""
    if wrapper == "hermes":
        d = ROLE_DIRS.get(agent_id)
        parts = ("Hermes", d) if d else None
    else:
        parts = AGENT_DIRS.get(agent_id)
    if not parts:
        return None
    path = CANON_DIR.joinpath("Agents", *parts, AVATAR_NAME)
    return path if path.is_file() else None


_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z",
    "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})

_HEAD_TTL_S = 3.0
_head_cache: tuple[float, str | None] | None = None


# ------------------------------------------------------------------ git

async def _git(*args: str, timeout: float = 15) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(CANON_DIR), *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, f"git {' '.join(args)}: истекло время ожидания ({timeout} с)"
    return proc.returncode or 0, out.decode("utf-8", "replace").strip()


async def head(force: bool = False) -> str | None:
    """Коммит канона. Кэш на несколько секунд: /api/projects и /api/agents
    сверяют его при каждом запросе."""
    global _head_cache
    now = time.monotonic()
    if not force and _head_cache and now - _head_cache[0] < _HEAD_TTL_S:
        return _head_cache[1]
    code, out = await _git("rev-parse", "HEAD")
    value = out if code == 0 and re.fullmatch(r"[0-9a-f]{40}", out) else None
    _head_cache = (now, value)
    return value


async def pull() -> tuple[bool, str]:
    """`git pull --ff-only` в клоне канона (deploy-ключ только на чтение)."""
    code, out = await _git("pull", "--ff-only", timeout=CANON_PULL_TIMEOUT_S)
    global _head_cache
    _head_cache = None
    return code == 0, out


# ------------------------------------------------------------- проекты

_FENCE = re.compile(r"^```ya?ml\s*$(.*?)^```\s*$", re.M | re.S)
_KV = re.compile(r"^([a-z_]+):\s*(.*?)\s*$")
_SECTION_WHY = re.compile(r"^##\s*1\.\s", re.M)
_SECTION_ANY = re.compile(r"^##\s", re.M)


def _header(text: str) -> dict | None:
    """YAML-шапка BRIEF.md как пары ключ: значение. Разбор построчный, а не
    yaml.safe_load: значения — свободный текст с двоеточиями, скобками и «—»,
    которые YAML-парсер прочёл бы иначе. Без поля project: шапки нет."""
    m = _FENCE.search(text)
    if not m:
        return None
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        kv = _KV.match(line.strip())
        if kv:
            out[kv.group(1)] = kv.group(2).strip().strip('"').strip("'")
    return out if out.get("project") else None


def _why(text: str) -> str:
    """Первый абзац раздела «## 1. Зачем проект» — описание карточки."""
    m = _SECTION_WHY.search(text)
    if not m:
        return ""
    rest = text[m.end():]
    body = rest.split("\n", 1)[1] if "\n" in rest else ""
    nxt = _SECTION_ANY.search(body)
    if nxt:
        body = body[:nxt.start()]
    for para in re.split(r"\n\s*\n", body.strip()):
        para = " ".join(para.split())
        if para:
            return para
    return ""


def _count_files(folders: list[str]) -> int:
    """Файлы папок проекта в клоне: без .gitignore-исключений это только документы —
    честная цифра вместо «0 файлов» до появления Библиотеки."""
    n = 0
    for f in folders:
        root = CANON_DIR / f
        if not root.is_dir():
            continue
        for p in root.rglob("*"):
            if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts):
                n += 1
    return n


def read_projects() -> list[dict]:
    root = CANON_DIR / "Projects"
    items: list[dict] = []
    if not root.is_dir():
        return items
    for d in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        brief = d / "BRIEF.md"
        if not d.is_dir() or not brief.is_file():
            continue
        text = brief.read_text(encoding="utf-8", errors="replace")
        h = _header(text)
        if not h:
            continue
        folder = h.get("folder") or f"Projects/{d.name}"
        folders = [x.strip() for x in re.split(r"\s+·\s+", folder) if x.strip()]
        items.append({
            "canon_key": h["project"],
            "name": h.get("name") or d.name,
            "dir": d.name,
            "domain": h.get("domain") or None,
            "folder": folder,
            "folders": folders,
            "owner": h.get("owner") or None,
            "lead_agent": h.get("lead_agent") or None,
            "goal_link": h.get("goal_link") or None,
            "status_text": h.get("status") or None,
            "readiness": h.get("readiness") or None,
            "next_gate": h.get("next_gate") or None,
            "canon_updated": h.get("updated") or None,
            "description": _why(text),
            "files_count": _count_files(folders),
        })
    return items


# -------------------------------------------------------------- агенты

def _table_rows(md: str) -> list[list[str]]:
    rows = []
    for line in md.splitlines():
        s = line.strip()
        if not s.startswith("|") or re.match(r"^\|\s*-", s):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        rows.append(cells)
    return rows


def _unbold(s: str) -> str:
    return re.sub(r"\*\*", "", s).strip()


def _strip_parens(s: str) -> str:
    return " ".join(re.sub(r"\([^)]*\)", "", s).split()).strip(" ,;")


def _characters() -> dict[str, dict]:
    """CHARACTERS.md по роли: имя (с прозвищем, как в каноне), легенда, изюминка."""
    path = CANON_DIR / "Agents" / "CHARACTERS.md"
    out: dict[str, dict] = {}
    if not path.is_file():
        return out
    for cells in _table_rows(path.read_text(encoding="utf-8", errors="replace")):
        if len(cells) < 5 or not cells[0].isdigit():
            continue
        role = _strip_parens(cells[1])
        full = _unbold(cells[2])
        m = re.match(r"^(.*?)\s*«(.+?)»\s*$", full)
        out[role] = {
            "title": full,
            "name": (m.group(1) if m else full).strip(),
            "nick": m.group(2) if m else "",
            "legend": cells[3].strip(),
            "quirk": cells[4].strip(),
        }
    return out


def _wrapper_of(cell: str) -> str | None:
    low = cell.lower()
    if low.startswith("claude code"):
        return "claude-code"
    if low.startswith("hermes"):
        return "hermes"
    if "harness" in low or "dsh" in low:
        return "dsh"
    return None


def _role_label(agent_cell: str, role_cell: str, known: set[str]) -> str:
    """Короткая роль. У ботов бригады роль стоит в колонке «Агент» (Монтажёр,
    SMM…) — она и главная; у Арчи, Миши и Димона там имя, а роль — префикс
    колонки «Роль» («Бригадир: …»). Известные роли — из CHARACTERS и карты
    профилей, чтобы «Видео по пайплайну: …» не стало ролью Монтажёра."""
    base = _strip_parens(_unbold(agent_cell))
    if base in known:
        return base
    m = re.match(r"^([^:,.]{2,40}?):\s", role_cell)
    prefix = m.group(1).strip() if m and len(m.group(1).split()) <= 3 else ""
    if prefix in known:
        return prefix
    return prefix or base


def _slug(s: str) -> str:
    s = s.lower().translate(_TRANSLIT)
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "agent"


def _initials(name: str) -> str:
    word = (name.split() or ["??"])[0]
    return word[:2].upper()


def read_agents() -> list[dict]:
    """Строки раздела «Сейчас» ROSTER.md — по одной карточке на строку."""
    path = CANON_DIR / "Agents" / "ROSTER.md"
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    # Только таблица «Сейчас»: «Позже» — список, не таблица, но на всякий случай
    # обрезаем по заголовку.
    later = re.search(r"^##\s*Позже", text, re.M)
    if later:
        text = text[:later.start()]
    chars = _characters()
    items: list[dict] = []
    hermes_seen = 0
    for cells in _table_rows(text):
        if len(cells) < 5 or not cells[0].isdigit():
            continue
        agent_cell, wrapper_cell, role_cell, tasks_cell = cells[1], cells[2], cells[3], cells[4]
        wrapper = _wrapper_of(wrapper_cell)
        if wrapper is None:
            continue
        known = set(chars) | set(ROLE_PROFILES)
        role = _role_label(agent_cell, role_cell, known)
        base_name = _strip_parens(_unbold(agent_cell))
        ch = chars.get(role) or {}
        if wrapper == "claude-code":
            aid, group = "orchestrator", "archie"
        elif wrapper == "dsh":
            aid, group = "dsh", "misha"
        else:
            aid, group = ROLE_PROFILES.get(role) or "hermes-" + _slug(role), "hermes"
            hermes_seen += 1
        title = ch.get("title") or base_name
        items.append({
            "id": aid,
            "group": group,
            "order": int(cells[0]),
            "title": title,
            "name": ch.get("name") or base_name,
            "nick": ch.get("nick") or "",
            "initials": _initials(ch.get("name") or base_name),
            "role": role,
            "role_full": role_cell.strip(),
            "tasks": tasks_cell.strip(),
            "wrapper": wrapper,
            "wrapper_full": wrapper_cell.strip(),
            "legend": ch.get("legend") or "",
            "quirk": ch.get("quirk") or "",
            "profile": aid if wrapper == "hermes" else None,
            "profile_known": (wrapper != "hermes") or (aid in ROLE_PROFILES.values()),
            # Портрет — avatar.png в папке роли канона; нет файла — инициалы.
            "portrait": f"/api/agents/{aid}/avatar" if avatar_path(aid, wrapper) else None,
        })
    # Порядок экрана: Арчи · Миша Deep · бригада (Димон первым, дальше по ROSTER)
    rank = {"archie": 0, "misha": 1, "hermes": 2}
    items.sort(key=lambda a: (rank[a["group"]], 0 if a["id"] == "hermes-dimon" else 1, a["order"]))
    return items


# ----------------------------------------------------------------- sync

def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9а-яё]+", "", (name or "").lower())


async def _sync_projects(items: list[dict]) -> dict:
    from . import context
    nodes = context.goals_map().get("nodes") or {}
    rows = [dict(r) for r in await db.fetch(
        "select id, name, node, source, canon_key, superseded_at from projects")]
    by_key = {r["canon_key"]: r for r in rows if r["canon_key"]}
    legacy_live = [r for r in rows if r["source"] == "app" and r["superseded_at"] is None]
    seen: set[str] = set()
    created = updated = rebound = 0
    for it in items:
        seen.add(it["canon_key"])
        fields = (it["name"], it["description"], it["folder"], it["domain"], it["owner"],
                  it["lead_agent"], it["goal_link"], it["status_text"], it["readiness"],
                  it["next_gate"], it["canon_updated"], it["files_count"])
        row = by_key.get(it["canon_key"])
        if row is not None:
            await db.execute(
                """update projects
                   set name = $2, description = $3, folder = $4, domain = $5, owner = $6,
                       lead_agent = $7, goal_link = $8, status_text = $9, readiness = $10,
                       next_gate = $11, canon_updated = $12, files_count = $13,
                       superseded_at = null, synced_at = now()
                   where id = $1""",
                row["id"], *fields,
            )
            updated += 1
            continue
        keys = {_norm(it["name"]), _norm(it["dir"])}
        match = next((r for r in legacy_live if _norm(r["name"]) in keys), None)
        node = match["node"] if match else (it["canon_key"] if it["canon_key"] in nodes else None)
        if match:
            # Сначала старая запись уходит из живых (уникальность имени — среди живых).
            await db.execute("update projects set superseded_at = now() where id = $1", match["id"])
            legacy_live.remove(match)
        new = await db.fetchrow(
            """insert into projects (name, description, node, source, canon_key, folder, domain,
                                     owner, lead_agent, goal_link, status_text, readiness,
                                     next_gate, canon_updated, files_count, synced_at)
               values ($1, $2, $3, 'canon', $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, now())
               returning id""",
            it["name"], it["description"], node, it["canon_key"], it["folder"], it["domain"],
            it["owner"], it["lead_agent"], it["goal_link"], it["status_text"], it["readiness"],
            it["next_gate"], it["canon_updated"], it["files_count"],
        )
        created += 1
        if match:
            for table in ("chats", "library_files", "approvals", "knowledge_base"):
                res = await db.execute(
                    f"update {table} set project_id = $2 where project_id = $1",
                    match["id"], new["id"],
                )
                if table == "chats":
                    rebound += int(res.split()[-1] or 0)
    superseded = 0
    for r in legacy_live:
        await db.execute("update projects set superseded_at = now() where id = $1", r["id"])
        superseded += 1
    for key, r in by_key.items():
        if key not in seen and r["superseded_at"] is None:
            await db.execute("update projects set superseded_at = now() where id = $1", r["id"])
            superseded += 1
    return {"created": created, "updated": updated, "rebound_chats": rebound,
            "superseded": superseded}


async def _sync_agents(items: list[dict]) -> None:
    """Реестр agents (табло, задачи, звёзды) — имена и роли из канона."""
    ids = []
    for a in items:
        ids.append(a["id"])
        await db.execute(
            """insert into agents (id, name, wrapper, role, active)
               values ($1, $2, $3, $4, true)
               on conflict (id) do update
                 set name = excluded.name, wrapper = excluded.wrapper,
                     role = excluded.role, active = true""",
            a["id"], a["title"], a["wrapper"], a["role"],
        )
    await db.execute("update agents set active = false where not (id = any($1::text[]))", ids)


_last_head: str | None = None
_lock = asyncio.Lock()


async def sync(force: bool = False) -> dict:
    """Пересобрать карточки, если сменился коммит канона (или force)."""
    global _last_head
    from . import agents as agents_mod
    async with _lock:
        h = await head(force=True)
        if not force and h and h == _last_head:
            return {"head": h, "changed": False}
        projects = read_projects()
        agent_items = read_agents()
        error = None
        summary: dict = {}
        try:
            summary = await _sync_projects(projects)
            await _sync_agents(agent_items)
        except Exception as exc:  # база лежит — реестр в памяти всё равно обновим
            error = f"{type(exc).__name__}: {exc}"[:300]
            log.error("canon.sync: %s", error)
        agents_mod.load(agent_items)
        _last_head = h
        try:
            await db.execute(
                """update canon_sync set head = $1, synced_at = now(), projects = $2,
                                         agents = $3, error = $4 where id""",
                h, len(projects), len(agent_items), error,
            )
        except Exception as exc:
            log.warning("canon_sync не записан: %s", exc)
        log.info("канон %s: проектов %d, агентов %d %s", (h or "?")[:7], len(projects),
                 len(agent_items), summary or "")
        return {"head": h, "changed": True, "projects": len(projects),
                "agents": len(agent_items), "error": error, **summary}


async def ensure_fresh() -> None:
    """Перед выдачей списка: коммит сменился — пересобрать. Дёшево: rev-parse с кэшем."""
    h = await head()
    if h != _last_head:
        await sync()


async def status() -> dict:
    row = await db.fetchrow("select head, synced_at, projects, agents, error from canon_sync where id")
    d = dict(row) if row else {}
    if d.get("synced_at") and isinstance(d["synced_at"], dt.datetime):
        d["synced_at"] = d["synced_at"].isoformat()
    d["head_short"] = (d.get("head") or "")[:7] or None
    return d
