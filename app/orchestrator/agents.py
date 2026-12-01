"""Собеседники в чате — реестр из канона (Agents/ROSTER.md + CHARACTERS.md,
решение владельца 07.09.2026), а не список в коде.

  orchestrator — Арчи, Claude Code на хосте (мост bridge.py);
  dsh          — Миша Deep, контейнер dsh (DeepSeek Harness);
  hermes-<роль> — восемь ботов бригады Hermes, каждый — свой профиль в
                  контейнере hermes (runners.py: `hermes -p <id> chat`), не default.

Реестр заполняет canon.sync (на старте и при смене коммита канона) через load().
То, чего в каноне нет, здесь есть только как настройка обёртки: outbox, где агент
оставляет файлы, и у dsh — список алиасов и алиас по умолчанию (модель ставит
профиль обёртки; в приложении модели показываются и меняются только у Арчи —
решение 04.09.2026). Заготовленных ответов в приложении нет: ошибка запуска
агента показывается в ветке как ошибка, а не глушится.
"""
from __future__ import annotations

from .config import AGENTS_DIR, OUTBOX_DIR

# Настройки обёрток — то, что не описывается в ROSTER.
_WRAPPERS: dict[str, dict] = {
    "claude-code": {
        "wrapper_title": "Claude Code",
        "models": None, "default_model": None,   # None = Claude Code по подписке
        "outbox": None, "outbox_in_container": None,
    },
    "hermes": {
        "wrapper_title": "Hermes",
        "models": None, "default_model": None,   # модель — в config.yaml профиля бота
        "outbox": str(OUTBOX_DIR / "hermes"),
        "outbox_in_container": str(OUTBOX_DIR / "hermes"),
    },
    "dsh": {
        "wrapper_title": "DeepSeek Harness (dsh)",
        # Только то, что разрешено ключу vkey_agent-dsh и объявлено провайдеру litellm
        # в settings.yaml оболочки: остальные алиасы шлюз отбивал бы по ключу (09.09.2026).
        "models": ["brain-deepseek", "brain-deepseek-reasoner",
                   "code-fallback", "bulk-free"],
        "default_model": "brain-deepseek",
        "outbox": str(AGENTS_DIR / "dsh" / "outbox"),
        "outbox_in_container": "/data/outbox",
    },
}

_REGISTRY: dict[str, dict] = {}
ORDER: list[str] = []

GROUPS = (
    ("archie", "Арчи"),
    ("misha", "Миша Deep"),
    ("hermes", "Бригада Hermes"),
)

_PUBLIC_FIELDS = ("id", "group", "title", "name", "nick", "initials", "role", "role_full",
                  "tasks", "wrapper", "wrapper_title", "wrapper_full", "legend", "quirk",
                  "profile", "portrait", "connected", "note", "why")


def load(items: list[dict]) -> None:
    """Реестр из канона. Точка статуса — по обёртке, как раньше: все три
    обёртки подключены; бот без заведённого профиля Hermes — честно «не подключён»."""
    global ORDER
    reg: dict[str, dict] = {}
    for it in items:
        w = _WRAPPERS.get(it["wrapper"]) or {}
        a = {**w, **it}
        a["wrapper_title"] = w.get("wrapper_title", it["wrapper"])
        a["connected"] = bool(it.get("profile_known", True))
        a["why"] = None if a["connected"] else f"профиль Hermes «{it['id']}» не заведён"
        a["note"] = f"{it['role']} · {a['wrapper_title']}"
        a["persona"] = _persona(a)
        reg[a["id"]] = a
    _REGISTRY.clear()
    _REGISTRY.update(reg)
    ORDER = [a["id"] for a in items]


def _persona(a: dict) -> str:
    """Обложка для ветки чата. У ботов Hermes полный профиль — в SOUL.md их
    профиля; здесь только имя, роль и место в Max Squad."""
    if a["id"] == "orchestrator":
        return ""   # у моста свой SYSTEM_PROMPT
    who = a["title"]
    if a["wrapper"] == "hermes":
        base = f"Ты — {who}, {a['role'].lower()} бригады Hermes в Max Squad."
    else:
        base = f"Ты — {who}, {a['role'].lower()} Max Squad в оболочке {a['wrapper_title']}."
    bits = [base]
    if a.get("legend"):
        bits.append(f"Легенда: {a['legend'].rstrip('.')}.")
    if a.get("quirk"):
        bits.append(f"Изюминка: {a['quirk'].rstrip('.')}.")
    if a.get("tasks"):
        bits.append(f"Твои задачи по брифам: {a['tasks'].rstrip('.')}.")
    return " ".join(bits)


def catalogue() -> list[dict]:
    """Список для /api/agents — без серверных полей (outbox, модели)."""
    return [{k: _REGISTRY[a].get(k) for k in _PUBLIC_FIELDS} for a in ORDER if a in _REGISTRY]


def groups() -> list[dict]:
    return [{"id": gid, "title": title,
             "items": [a["id"] for a in catalogue() if a["group"] == gid]}
            for gid, title in GROUPS]


def get(agent_id: str) -> dict | None:
    return _REGISTRY.get(agent_id)


class NotConnected(RuntimeError):
    """Агент не подключён: снятый OpenCode (старые ветки остаются читаемыми),
    бот без профиля или неизвестный id."""

    def __init__(self, agent_id: str):
        a = _REGISTRY.get(agent_id, {})
        self.agent_id = agent_id
        super().__init__(f"{a.get('title', agent_id)} не подключён к приложению.")
