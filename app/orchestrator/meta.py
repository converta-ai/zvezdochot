"""Состав экранов.

Демо-данных в приложении нет ни на одном экране. Экран, который ещё не сдан,
здесь помечен честно: «сдаётся отдельно». Это же ответ на вопрос
«где уже живое, а где ещё нет».

Порядок сдачи, заданный владельцем 27.08.2026: чат, календарь и цели, агенты,
проекты, утверждение, библиотека, аналитика.
"""
from __future__ import annotations

SCREENS = [
    {"id": "chat", "title": "Главный чат", "live": True, "order": 1,
     "source": "ветки и вложения в PostgreSQL, ответ через мост к Claude Code, "
               "модели из LiteLLM, файлы в библиотеке на диске"},
    {"id": "calendar", "title": "Календарь и цели", "live": True, "order": 2,
     "source": "calendar/ через cal, карта целей из goals.yml"},
    {"id": "agents", "title": "Мои агенты", "live": True, "order": 3,
     "source": "Agents/ROSTER.md + CHARACTERS.md канона (CANON_DIR); "
               "модели — только у Арчи, внутри его карточки (archie_models)"},
    {"id": "projects", "title": "Проекты", "live": True, "order": 4,
     "source": "Projects/*/BRIEF.md канона: YAML-шапка и первый абзац "
               "«Зачем проект»; пересборка при смене коммита канона"},
    {"id": "approvals", "title": "Утверждение", "live": False, "order": 5,
     "empty": "Экран сдаётся отдельно"},
    {"id": "library", "title": "Библиотека", "live": False, "order": 6,
     "empty": "Экран сдаётся отдельно; файлы из чата уже складываются в библиотеку"},
    {"id": "analytics", "title": "Аналитика", "live": False, "order": 7,
     "empty": "Экран сдаётся отдельно"},
    {"id": "mail", "title": "Почта", "live": True, "order": 8,
     "source": "входящие из таблицы inbox (тело письма — карточкой в библиотеке), "
               "исходящие из outbox: черновик заводит агент, отправку одобряет владелец, "
               "письмо уходит через Cloudflare Email Sending с example.com"},
]


def payload() -> dict:
    return {
        "screens": SCREENS,
        "live": [s["id"] for s in SCREENS if s["live"]],
        "empty": [s["id"] for s in SCREENS if not s["live"]],
    }
