"""Переписка: ветки в PostgreSQL, ответы агентов из канона, статус «думает/ответил».

Ветка заводится либо с собеседником (агент из реестра agents.py — Арчи, Миша
Deep, боты бригады Hermes), либо с проектом (карточка из канона). Проектную
ветку ведёт Оркестратор с контекстом проекта. Ветку агента ведёт сам агент:
Оркестратор — через мост bridge.py (модель — позиции его карточки, archie.py),
боты Hermes и dsh — через runners.py (docker exec в контейнер агента). Перед ответом агент получает блок ПАМЯТЬ
(memory.recall), после ответа обмен записывается в память (memory.remember),
а файлы из outbox агента переезжают в библиотеку и прикладываются к ответу.
"""
from __future__ import annotations

import logging
import time

from . import (agents, archie, bridge, context, db, library, memory, modes, projects,
               ratelimit, runners)

log = logging.getLogger("orchestrator.chat")


async def latest_chat() -> str | None:
    """Экран чата открывает последнюю ветку. Нет ни одной — вернём пусто:
    придумывать ветку за владельца не нужно, экран покажет пустое состояние."""
    row = await db.fetchrow(
        """select id from chats
           order by coalesce(last_message_at, created_at) desc limit 1"""
    )
    return str(row["id"]) if row else None


async def create(agent_id: str | None = None, project_id: str | None = None) -> str:
    """Новая ветка. Проект и собеседник совместимы: проектную ветку ведёт
    выбранный агент, без выбора — Оркестратор (пункт 2 постановки 28.08)."""
    if project_id:
        project = await projects.get(project_id)
        if project is None:
            raise LookupError("проекта с таким id нет")
        leader = agent_id or "orchestrator"
        if agents.get(leader) is None:
            raise LookupError(f"нет собеседника «{agent_id}»")
        row = await db.fetchrow(
            """insert into chats (kind, title, agent, project_id, ref)
               values ('project', $1, $2, $3, $4) returning id""",
            project["name"], leader, project_id, project.get("node"),
        )
        return str(row["id"])

    agent = agents.get(agent_id or "")
    if agent is None:
        raise LookupError(f"нет собеседника «{agent_id}»")
    row = await db.fetchrow(
        """insert into chats (kind, title, agent, ref)
           values ('agent', $1, $2, $2) returning id""",
        agent["title"], agent_id,
    )
    return str(row["id"])


async def set_mode(chat_id: str, mode: str | None) -> dict:
    """Режим ветки Plan / Act (чат v1.5): null — оба тумблера выключены."""
    if mode is not None and mode not in modes.MODES:
        raise ValueError(f"режим может быть только plan, act или пусто, не «{mode}»")
    row = await db.fetchrow(
        "update chats set mode = $2 where id = $1 returning id, mode", chat_id, mode
    )
    if row is None:
        raise LookupError("ветки с таким id нет")
    return {"id": str(row["id"]), "mode": row["mode"]}


async def set_agent(chat_id: str, agent_id: str) -> dict:
    """Смена собеседника ветки (пункт 3 постановки 28.08).

    Сессия контейнерного агента обнуляется: она принадлежала прежнему
    собеседнику, новый начнёт со свежей (историю ветки он получит блоком).
    У агентской ветки заголовок и ref следуют за собеседником, у проектной —
    остаются проектом.
    """
    ch = await get(chat_id)
    if ch is None:
        raise LookupError("ветки с таким id нет")
    agent = agents.get(agent_id)
    if agent is None:
        raise LookupError(f"нет собеседника «{agent_id}»")
    # Новый ведущий выбывает из участников конференции: он и так отвечает первым.
    if ch["kind"] == "project":
        row = await db.fetchrow(
            """update chats set agent = $2, model = null, agent_session_id = null,
                                participants = array_remove(participants, $2)
               where id = $1 returning id, agent, model""",
            chat_id, agent_id,
        )
    else:
        row = await db.fetchrow(
            """update chats set agent = $2, model = null, agent_session_id = null,
                                title = $3, ref = $2,
                                participants = array_remove(participants, $2)
               where id = $1 returning id, agent, model""",
            chat_id, agent_id, agent["title"],
        )
    return {"id": str(row["id"]), "agent": row["agent"], "model": row["model"]}


async def get(chat_id: str) -> dict | None:
    row = await db.fetchrow(
        """select c.id, c.kind, c.title, c.agent, c.model, c.project_id,
                  c.claude_session_id, c.agent_session_id, c.participants,
                  c.mode, p.name as project_name
           from chats c left join projects p on p.id = c.project_id
           where c.id = $1""",
        chat_id,
    )
    return dict(row) if row else None


async def set_participants(chat_id: str, participants: list[str]) -> dict:
    """Конференция v1: дополнительные собеседники ветки. Ведущий в список не
    входит — он отвечает первым и так; неизвестные id отбрасываются с ошибкой."""
    ch = await get(chat_id)
    if ch is None:
        raise LookupError("ветки с таким id нет")
    seen: list[str] = []
    for pid in participants:
        if pid == ch["agent"] or pid in seen:
            continue
        if agents.get(pid) is None:
            raise ValueError(f"нет собеседника «{pid}»")
        seen.append(pid)
    row = await db.fetchrow(
        "update chats set participants = $2 where id = $1 returning id, participants",
        chat_id, seen,
    )
    return {"id": str(row["id"]), "participants": list(row["participants"] or [])}


async def history(chat_id: str, limit: int = 100) -> list[dict]:
    rows = await db.fetch(
        """select m.id, m.role, m.body, m.status, m.route, m.model, m.duration_ms,
                  m.fallback_reason, m.error, m.created_at,
                  (select j.caller from call_journal j
                    where j.message_id = m.id
                    order by j.id desc limit 1) as caller
           from messages m where m.chat_id = $1
           order by m.created_at, m.id
           limit $2""",
        chat_id, limit,
    )
    items = [dict(r) for r in rows]
    if not items:
        return items

    files = await db.fetch(
        """select mf.message_id, f.id, f.category, f.title, f.mime, f.size_bytes,
                  f.source, f.created_at, f.deleted_at
           from message_files mf join library_files f on f.id = mf.file_id
           where mf.message_id = any($1::bigint[])
           order by f.created_at""",
        [i["id"] for i in items],
    )
    by_msg: dict[int, list[dict]] = {}
    for f in files:
        card = {
            "id": str(f["id"]), "category": f["category"], "title": f["title"],
            "size_human": library.human_size(f["size_bytes"]),
            "url": f"/api/library/files/{f['id']}/raw",
            "deleted": f["deleted_at"] is not None,
        }
        by_msg.setdefault(f["message_id"], []).append(card)
    for item in items:
        item["files"] = by_msg.get(item["id"], [])
    return items


async def chats() -> list[dict]:
    rows = await db.fetch(
        """select c.id, c.kind, c.title, c.agent, c.model, c.project_id,
                  c.participants, c.mode, p.name as project_name,
                  c.created_at, c.last_message_at,
                  (select count(*) from messages m where m.chat_id = c.id) as messages,
                  (select m.body from messages m
                    where m.chat_id = c.id and m.status = 'done'
                    order by m.created_at desc, m.id desc limit 1) as preview
           from chats c
           left join projects p on p.id = c.project_id
           order by coalesce(c.last_message_at, c.created_at) desc"""
    )
    out = []
    for r in rows:
        item = dict(r)
        item["id"] = str(item["id"])
        item["project_id"] = str(item["project_id"]) if item["project_id"] else None
        a = agents.get(item["agent"]) or {}
        # Выбора модели в ветке нет (07.09.2026): у Арчи модель — позиции его
        # карточки, у остальных — профиль обёртки, и в приложении она не
        # показывается (решение 04.09). Старое значение в строке не выдаётся.
        item["model"] = None
        item["agent_title"] = a.get("title", item["agent"])
        item["initials"] = a.get("initials", "??")
        item["connected"] = a.get("connected", False)
        out.append(item)
    return out


async def _attach(message_id: int, file_ids: list[str], chat_id: str) -> None:
    """Прикрепление файла к сообщению. Файл уже в библиотеке — здесь только связь."""
    for fid in file_ids:
        await db.execute(
            """insert into message_files (message_id, file_id) values ($1, $2)
               on conflict do nothing""",
            message_id, fid,
        )
        await db.execute(
            "update library_files set chat_id = coalesce(chat_id, $2) where id = $1",
            fid, chat_id,
        )


async def _history_block(chat_id: str, limit: int = 12) -> str:
    """Последние реплики ветки — для агентов без своих сессий (dsh)."""
    rows = await db.fetch(
        """select role, body from (
             select role, body, created_at, id from messages
             where chat_id = $1 and status = 'done' and body <> ''
             order by created_at desc, id desc limit $2
           ) t order by created_at, id""",
        chat_id, limit,
    )
    if len(rows) <= 1:
        return ""
    lines = ["ИСТОРИЯ ЭТОЙ ВЕТКИ (последние реплики, свежие внизу):"]
    for r in rows:
        who = "Владелец" if r["role"] == "user" else "ты"
        lines.append(f"  {who}: " + " ".join(r["body"].split())[:600])
    lines.append("КОНЕЦ ИСТОРИИ.")
    return "\n".join(lines)


async def _project_block(chat: dict) -> str:
    """Блок ПРОЕКТ — каждому агенту при каждом обмене (Пакет 2 п.B).
    Стоит в промте рано, среди стабильных блоков: он меняется редко и
    попадает в кэшируемый префикс (Пакет 2 п.C)."""
    if not chat["project_id"]:
        return ""
    return await context.project_block(str(chat["project_id"]))


async def _attachments_block(file_ids: list[str], for_orchestrator: bool) -> str | None:
    """Вложения к конкретному сообщению — изменчивый блок, идёт в конец промта."""
    if not file_ids:
        return None
    cards = await library.cards(file_ids)
    if not cards:
        return None
    lines = "\n".join(
        f"  - {c['title']} ({c['category_title']}, {c['size_human']})" for c in cards
    )
    note = ("содержимое тебе недоступно — инструментов у тебя нет"
            if for_orchestrator else
            "скачать содержимое ты не можешь, ориентируйся на имена")
    return ("К сообщению приложены файлы из библиотеки приложения "
            f"({note}):\n" + lines)


def _mode_block(chat: dict) -> str:
    """РЕЖИМ ВЕТКИ — префикс к сообщению (чат v1.5). Стоит последним перед
    сообщением: режим переключается чаще, чем персона и проект, и не должен
    ломать кэшируемый префикс промта."""
    return modes.prefix(chat.get("mode"))   # текст сам начинается с «РЕЖИМ ВЕТКИ: …»


def _agent_preamble(agent: dict) -> str:
    lines = [agent.get("persona") or f"Ты — {agent['title']} в приложении Max Squad.",
             "Отвечаешь владельцу в его чате. Язык — русский, на «ты», по делу."]
    outbox = agent.get("outbox_in_container")
    if outbox:
        lines.append(
            f"Готовые файлы (документы, картинки, код) сохраняй в каталог {outbox} — "
            "приложение заберёт их оттуда в общую библиотеку и покажет владельцу."
        )
    return "\n".join(lines)


async def _run_container_agent(chat: dict, chat_id: str, text: str,
                               model: str | None,
                               file_ids: list[str]) -> tuple[str, str, str | None]:
    """Обмен с hermes/dsh. Возвращает (ответ, алиас модели, сессия)."""
    agent = agents.get(chat["agent"]) or {}
    # Порядок блоков — стабильные вперёд, изменчивые в конец (Пакет 2 п.C):
    # персона и правило outbox → ПРОЕКТ → КОНТЕКСТ (цели, направления, день,
    # время) → ПАМЯТЬ → вложения → история → сообщение. Одинаковое начало
    # каждого обмена даёт провайдерскому кэшу промпта совпадающий префикс.
    blocks = [
        _agent_preamble(agent),
        await _project_block(chat),
        await context.build_context(),
        await memory.block(text),
        await _attachments_block(file_ids, for_orchestrator=False) or "",
    ]
    session_id = chat.get("agent_session_id")
    if not runners.has_runner(chat["agent"]):
        raise agents.NotConnected(chat["agent"])
    if chat["agent"] == "dsh" or not session_id:
        blocks.append(await _history_block(chat_id))
    blocks.append(_mode_block(chat))
    blocks.append("СООБЩЕНИЕ ВЛАДЕЛЬЦА:\n" + text)
    prompt = "\n\n".join(b for b in blocks if b)

    result = await runners.run(chat["agent"], prompt, model, session_id,
                               mode=chat.get("mode"))
    # В журнал: алиас dsh или профиль бота Hermes (его модель приложение не знает).
    picked = model or agent.get("default_model") or f"hermes:{agent.get('profile') or '?'}"
    return result.text, picked, result.session_id


async def send(chat_id: str, text: str, file_ids: list[str] | None = None) -> dict:
    """Один обмен. Лимит в минуту проверяется до записи, чтобы не копить мусор."""
    await ratelimit.check(chat_id)
    file_ids = file_ids or []

    chat = await get(chat_id)
    if chat is None:
        raise LookupError("ветки с таким id нет")

    agent = agents.get(chat["agent"]) or {}
    if not agent.get("connected"):
        row = await db.fetchrow(
            """insert into messages (chat_id, role, body, status)
               values ($1, 'user', $2, 'done') returning id""",
            chat_id, text,
        )
        await _attach(row["id"], file_ids, chat_id)
        await db.execute("update chats set last_message_at = now() where id = $1", chat_id)
        raise agents.NotConnected(chat["agent"])

    # Арчи: позиция его карточки (основная или альтернатива) решается сейчас —
    # в журнал уходит снапшот: позиция, её версия и фактическая модель.
    # Контейнерные агенты: модель — профиль обёртки, выбора в ветке нет.
    route, model, slot, slot_version = await _route_of(chat)

    user_row = await db.fetchrow(
        """insert into messages (chat_id, role, body, status)
           values ($1, 'user', $2, 'done') returning id""",
        chat_id, text,
    )
    await _attach(user_row["id"], file_ids, chat_id)

    placeholder = await db.fetchrow(
        """insert into messages (chat_id, role, body, status)
           values ($1, 'assistant', '', 'thinking') returning id""",
        chat_id,
    )
    message_id = placeholder["id"]
    journal_id = await _journal_open(chat, model, chat_id, message_id, route, slot, slot_version)
    result = await _exchange(chat, chat_id, text, model, file_ids, message_id, journal_id,
                             route=route)

    # Конференция v1: после ведущего — участники по очереди, каждый со своим
    # пузырём и своей записью в журнале. Ошибка участника не глушится (пузырь
    # ошибки в ветке), но и не обрывает очередь остальных.
    conference = await _conference_round(chat, chat_id, text, file_ids)
    if conference:
        result["conference"] = conference
    return result


async def _route_of(chat: dict) -> tuple[dict | None, str | None, str | None, int | None]:
    """(маршрут Арчи, модель для журнала, позиция, версия) для ведущего ветки."""
    if chat["agent"] != "orchestrator":
        return None, None, None, None
    route = await archie.route()
    return route, route["model"], route["position"], route.get("version")


async def _conference_round(chat: dict, chat_id: str, text: str,
                            file_ids: list[str]) -> list[dict]:
    out: list[dict] = []
    for pid in (chat.get("participants") or []):
        agent = agents.get(pid)
        if agent is None or pid == chat["agent"]:
            continue
        sub = {**chat, "agent": pid, "agent_session_id": None,
               "claude_session_id": None, "_conference": True}
        # Участник-контейнер отвечает на модели своего профиля; Арчи-участник —
        # по позициям своей карточки, как и в роли ведущего.
        p_route, p_model, p_slot, p_ver = await _route_of(sub)
        placeholder = await db.fetchrow(
            """insert into messages (chat_id, role, body, status)
               values ($1, 'assistant', '', 'thinking') returning id""",
            chat_id,
        )
        journal_id = await _journal_open(sub, p_model, chat_id, placeholder["id"],
                                         p_route, p_slot, p_ver)
        try:
            r = await _exchange(sub, chat_id, text, p_model, file_ids,
                                placeholder["id"], journal_id, route=p_route)
            out.append({"agent": pid, **r})
        except Exception as exc:
            out.append({"agent": pid, "message_id": placeholder["id"],
                        "error": f"{type(exc).__name__}: {exc}"[:300]})
    return out


def _claimed_route(chat: dict, route: dict | None) -> str:
    if chat["agent"] != "orchestrator":
        return "agent"
    return "litellm" if (route or {}).get("via_litellm") else "claude-code"


async def _journal_open(chat: dict, model: str | None, chat_id: str, message_id: int,
                        route: dict | None = None,
                        slot: str | None = None, slot_version: int | None = None) -> int:
    """Дельта 5: запись в журнал ДО запуска. Если API умрёт до финализации,
    recovery-проход на старте закроет строку как interrupted. slot/slot_version —
    позиция карточки Арчи и её версия (журнал «позиция → версия → модель»)."""
    row = await db.fetchrow(
        """insert into call_journal (caller, route, model, chat_id, message_id,
                                     slot, slot_version)
           values ($1, $2, $3, $4, $5, $6, $7) returning id""",
        chat["agent"], _claimed_route(chat, route), model, chat_id, message_id,
        slot, slot_version,
    )
    return row["id"]


async def retry(chat_id: str) -> dict:
    """Ручной повтор последнего прерванного обмена: тот же вопрос, тот же пузырь.

    Повторяется только interrupted или error — живой или удавшийся обмен
    повторять нечего. Новый user-дубль не создаётся: placeholder возвращается
    в thinking и проживает обмен заново, с новой записью в журнале."""
    await ratelimit.check(chat_id)
    chat = await get(chat_id)
    if chat is None:
        raise LookupError("ветки с таким id нет")
    agent = agents.get(chat["agent"]) or {}
    if not agent.get("connected"):
        raise agents.NotConnected(chat["agent"])
    last = await db.fetchrow(
        """select id, status from messages
           where chat_id = $1 and role = 'assistant'
           order by created_at desc, id desc limit 1""",
        chat_id,
    )
    if last is None or last["status"] not in ("interrupted", "error"):
        raise ValueError("последний обмен в порядке — повторять нечего")
    user = await db.fetchrow(
        """select id, body from messages
           where chat_id = $1 and role = 'user' and id < $2
           order by id desc limit 1""",
        chat_id, last["id"],
    )
    if user is None:
        raise ValueError("не нашёл вопрос, к которому относился прерванный ответ")
    files = await db.fetch(
        "select file_id from message_files where message_id = $1", user["id"])
    file_ids = [str(f["file_id"]) for f in files]
    await db.execute(
        "update messages set status = 'thinking', error = null, body = '' where id = $1",
        last["id"],
    )
    # Позиция Арчи берётся заново: повтор идёт на ту модель, что стоит СЕЙЧАС.
    # У контейнерного агента выбора нет — модель из профиля обёртки.
    route, model, slot, slot_version = await _route_of(chat)
    journal_id = await _journal_open(chat, model, chat_id, last["id"], route, slot, slot_version)
    return await _exchange(chat, chat_id, user["body"], model, file_ids, last["id"], journal_id,
                           route=route)


async def recover_interrupted() -> None:
    """Recovery-проход на старте API (дельта 5): до приёма трафика закрыть
    обмены, прерванные перезапуском. interrupted — не error: перезапуск
    не означает, что вызов был плохим, его можно повторить кнопкой."""
    rows = await db.fetch(
        """update call_journal
           set status = 'interrupted', finished_at = now()
           where status = 'running'
           returning message_id""",
    )
    msg_ids = [r["message_id"] for r in rows if r["message_id"] is not None]
    if msg_ids:
        await db.execute(
            """update messages
               set status = 'interrupted', error = 'обмен прерван перезапуском API'
               where id = any($1::bigint[]) and status = 'thinking'""",
            msg_ids,
        )
    stale = await db.fetch(
        """update messages
           set status = 'interrupted',
               error = 'обмен прерван перезапуском API (записи в журнале нет)'
           where status = 'thinking'
           returning id""",
    )
    if rows or stale:
        log.warning("recovery: журнал running→interrupted: %d, закрыто зависших сообщений: %d",
                    len(rows), len(msg_ids) + len(stale))


async def _exchange(chat: dict, chat_id: str, text: str, model: str | None,
                    file_ids: list[str], message_id: int, journal_id: int,
                    route: dict | None = None) -> dict:
    agent = agents.get(chat["agent"]) or {}
    is_orchestrator = chat["agent"] == "orchestrator"
    exchange_started = time.monotonic()
    position = position_version = None

    try:
        if is_orchestrator:
            parts = [await memory.block(text),
                     await _attachments_block(file_ids, for_orchestrator=True)]
            if chat.get("_conference"):
                # Участник конференции отвечает без своей сессии — историю
                # ветки получает блоком, как dsh.
                parts.append(await _history_block(chat_id))
            extra = "\n\n".join(p for p in parts if p) or None
            session_id = str(chat["claude_session_id"]) if chat["claude_session_id"] else None
            # Режим ветки — префикс к сообщению; в память и в поиск по ней
            # уходит исходный текст владельца, без служебного блока.
            mode_block = _mode_block(chat)
            sent = f"{mode_block}\n\n{text}" if mode_block else text
            answer = await bridge.ask(sent, chat_id=chat_id, session_id=session_id,
                                      route=route, extra_context=extra,
                                      project_context=await _project_block(chat) or None)
            body, used_route, used_model = answer.text, answer.route, answer.model
            duration_ms, fallback = answer.duration_ms, answer.fallback_reason
            position, position_version = answer.position, answer.position_version
        else:
            started = time.monotonic()
            body, used_model, agent_session = await _run_container_agent(
                chat, chat_id, text, model, file_ids)
            used_route, fallback = "agent", None
            duration_ms = int((time.monotonic() - started) * 1000)
    except agents.NotConnected:
        raise
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"[:500]
        await db.execute(
            "update messages set status = 'error', error = $2 where id = $1",
            message_id, detail,
        )
        await db.execute(
            """update call_journal
               set status = 'error', error = $2, duration_ms = $3, finished_at = now()
               where id = $1""",
            journal_id, detail, int((time.monotonic() - exchange_started) * 1000),
        )
        await db.execute(
            """insert into model_calls (caller, route, model, chat_id, ok, note)
               values ($1, $2, $3, $4, false, $5)""",
            chat["agent"], _claimed_route(chat, route),
            model or agent.get("default_model") or "claude-code", chat_id, detail[:200],
        )
        log.error("чат %s (%s): ответ не получен — %s", chat_id, chat["agent"], detail)
        raise

    await db.execute(
        """update messages
           set body = $2, status = 'done', route = $3, model = $4,
               duration_ms = $5, fallback_reason = $6
           where id = $1""",
        message_id, body, used_route, used_model, duration_ms, fallback,
    )

    # Сессия закрепляется только за ведущим ветки: участник конференции
    # отвечает без сессии, и записывать её за веткой было бы подменой.
    if chat.get("_conference"):
        await db.execute("update chats set last_message_at = now() where id = $1", chat_id)
    elif is_orchestrator and answer.session_id:
        await db.execute(
            "update chats set claude_session_id = $2, last_message_at = now() where id = $1",
            chat_id, answer.session_id,
        )
    elif not is_orchestrator and agent_session:
        await db.execute(
            "update chats set agent_session_id = $2, last_message_at = now() where id = $1",
            chat_id, agent_session,
        )
    else:
        await db.execute("update chats set last_message_at = now() where id = $1", chat_id)

    # Файлы, созданные агентом за этот обмен, — в библиотеку и к ответу.
    # В режиме «План» приём выключен на сервере: в библиотеку и очередь
    # утверждений ничего не попадает; оставленное в outbox называется вслух.
    agent_files: list[dict] = []
    if not is_orchestrator and agent.get("outbox"):
        if chat.get("mode") == "plan":
            left = library.outbox_count(agent["outbox"])
            if left:
                note = (f"\n\n[Режим «План»: агент оставил в outbox файлов — {left}; "
                        "в библиотеку они не приняты. Переключи ветку в «Действие», "
                        "чтобы принять их следующим ответом.]")
                body += note
                await db.execute("update messages set body = $2 where id = $1",
                                 message_id, body)
        else:
            agent_files = await library.collect_outbox(
                chat["agent"], agent["outbox"],
                chat_id=chat_id, project_id=str(chat["project_id"]) if chat["project_id"] else None,
            )
            skipped = [f["skipped"] for f in agent_files if "skipped" in f]
            agent_files = [f for f in agent_files if "id" in f]
            if agent_files:
                await _attach(message_id, [f["id"] for f in agent_files], chat_id)
            if skipped:
                # Файл агента не читается приложением — не молчим и не роняем ответ.
                body += ("\n\n[Файлы в outbox не приняты в библиотеку: "
                         + "; ".join(skipped[0]) + ". Нужны права на чтение для приложения.]")
                await db.execute("update messages set body = $2 where id = $1",
                                 message_id, body)

    # Журнал: фактический маршрут и модель; у Арчи — и позиция, на которой
    # ответ получен (резерв при лимите подписки — отдельная позиция и версия).
    await db.execute(
        """update call_journal
           set status = 'ok', route = $2, model = $3, duration_ms = $4, finished_at = now(),
               slot = coalesce($5, slot), slot_version = coalesce($6, slot_version)
           where id = $1""",
        journal_id, used_route, used_model, duration_ms, position, position_version,
    )
    await db.execute(
        """insert into model_calls (caller, route, model, chat_id, duration_ms, ok)
           values ($1, $2, $3, $4, $5, true)""",
        chat["agent"], used_route, used_model, chat_id, duration_ms,
    )

    # Эпизод в память: что спросили и что ответили. Не роняет чат при сбое.
    episode = (f"Ветка «{chat.get('project_name') or chat.get('title')}», "
               f"агент {agent.get('title', chat['agent'])}.\n"
               f"Владелец: {' '.join(text.split())[:700]}\n"
               f"Ответ: {' '.join(body.split())[:900]}")
    await memory.remember(chat["agent"], episode, chat_id=chat_id,
                          project_id=str(chat["project_id"]) if chat["project_id"] else None)

    return {
        "message_id": message_id,
        "body": body,
        "route": used_route,
        "model": used_model,
        "duration_ms": duration_ms,
        "fallback_reason": fallback,
        "files": [
            {"id": f["id"], "category": f["category"], "title": f["title"],
             "size_human": f["size_human"], "url": f["url"], "deleted": False}
            for f in agent_files
        ],
    }
