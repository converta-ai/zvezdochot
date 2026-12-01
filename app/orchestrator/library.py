"""Библиотека файлов.

Файл лежит на диске сервера: LIBRARY_DIR/<категория>/<uuid><расширение>.
В базе — карточка: имя, категория, размер, откуда пришёл. Имя с диска
никогда не собирается из пользовательского: только uuid и расширение
из белого списка — иначе загрузка становится способом положить файл
куда угодно на сервере.

Категорий четыре, как на экране: Документы, Картинки, Видео, Аудио.
Определяются по MIME и расширению; что не опознано — Документы.
"""
from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path

from . import approvals, db
from .config import LIBRARY_DIR, LIBRARY_MAX_BYTES

log = logging.getLogger("orchestrator.library")

CATEGORIES = {
    "doc": "Документы",
    "img": "Картинки",
    "vid": "Видео",
    "aud": "Аудио",
}

_EXT = {
    "img": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".avif", ".heic", ".bmp"},
    "vid": {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"},
    "aud": {".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac", ".opus"},
}

_SAFE_EXT = re.compile(r"^\.[a-z0-9]{1,8}$")


class TooLarge(ValueError):
    pass


def category_of(filename: str, mime: str) -> str:
    ext = Path(filename or "").suffix.lower()
    for cat, exts in _EXT.items():
        if ext in exts:
            return cat
    head = (mime or "").split("/")[0].lower()
    if head == "image":
        return "img"
    if head == "video":
        return "vid"
    if head == "audio":
        return "aud"
    return "doc"


def _stored_name(filename: str) -> str:
    """uuid + расширение. Пользовательское имя на диск не попадает вообще."""
    ext = Path(filename or "").suffix.lower()
    if not _SAFE_EXT.match(ext):
        ext = ""
    return f"{uuid.uuid4().hex}{ext}"


def path_of(category: str, stored_name: str) -> Path:
    return LIBRARY_DIR / category / stored_name


def human_size(n: int) -> str:
    for unit, step in (("ГБ", 1024 ** 3), ("МБ", 1024 ** 2), ("КБ", 1024)):
        if n >= step:
            v = n / step
            return f"{v:.1f}".rstrip("0").rstrip(".").replace(".", ",") + " " + unit
    return f"{n} Б"


async def save_stream(stream, *, filename: str, mime: str,
                      chat_id: str | None = None,
                      project_id: str | None = None,
                      source: str = "upload") -> dict:
    """Пишет поток на диск, затем заводит карточку. Потолок — LIBRARY_MAX_BYTES.

    Порядок важен: сначала диск, потом база. Если запись оборвалась, в библиотеке
    не появится карточка без файла — а обратное (файл без карточки) чинится
    уборкой каталога и ничего не ломает.
    """
    title = (filename or "файл").strip()[:200] or "файл"
    category = category_of(title, mime)
    stored = _stored_name(title)
    target = path_of(category, stored)
    target.parent.mkdir(parents=True, exist_ok=True)

    size = 0
    try:
        with target.open("wb") as fh:
            async for chunk in stream:
                size += len(chunk)
                if size > LIBRARY_MAX_BYTES:
                    raise TooLarge(
                        f"файл больше {LIBRARY_MAX_BYTES // (1024 * 1024)} МБ"
                    )
                fh.write(chunk)
    except Exception:
        target.unlink(missing_ok=True)
        raise

    if size == 0:
        target.unlink(missing_ok=True)
        raise ValueError("пустой файл")

    row = await db.fetchrow(
        """insert into library_files
             (category, title, stored_name, mime, size_bytes, source, chat_id, project_id)
           values ($1, $2, $3, $4, $5, $6, $7, $8)
           returning id, category, title, mime, size_bytes, source, created_at""",
        category, title, stored, (mime or "")[:120], size, source, chat_id, project_id,
    )
    log.info("библиотека: принят %s (%s, %s)", title, category, human_size(size))
    return _card(row)


def _card(row) -> dict:
    d = dict(row)
    d["id"] = str(d["id"])
    d["size_human"] = human_size(d["size_bytes"])
    d["category_title"] = CATEGORIES.get(d["category"], d["category"])
    d["url"] = f"/api/library/files/{d['id']}/raw"
    return d


async def listing(category: str | None = None, limit: int = 200) -> list[dict]:
    rows = await db.fetch(
        """select id, category, title, mime, size_bytes, source, chat_id, project_id, created_at
           from library_files
           where deleted_at is null and ($1::text is null or category = $1)
           order by created_at desc
           limit $2""",
        category, limit,
    )
    return [_card(r) for r in rows]


async def counts() -> dict[str, int]:
    rows = await db.fetch(
        """select category, count(*) as c from library_files
           where deleted_at is null group by category"""
    )
    out = {c: 0 for c in CATEGORIES}
    for r in rows:
        out[r["category"]] = r["c"]
    return out


async def get(file_id: str) -> dict | None:
    row = await db.fetchrow(
        """select id, category, title, stored_name, mime, size_bytes, source, created_at
           from library_files where id = $1 and deleted_at is null""",
        file_id,
    )
    if row is None:
        return None
    card = _card(row)
    card["stored_name"] = row["stored_name"]
    card["path"] = str(path_of(row["category"], row["stored_name"]))
    return card


async def cards(file_ids: list[str]) -> list[dict]:
    if not file_ids:
        return []
    rows = await db.fetch(
        """select id, category, title, mime, size_bytes, source, created_at
           from library_files where id = any($1::uuid[]) and deleted_at is null""",
        file_ids,
    )
    return [_card(r) for r in rows]


def outbox_count(outbox: str) -> int:
    """Сколько файлов агент оставил в outbox (режим «План»: приём выключен,
    но факт должен быть виден в ветке, а не пропасть молча)."""
    root = Path(outbox)
    if not root.is_dir():
        return 0
    return sum(1 for p in root.iterdir() if p.is_file() and not p.name.startswith("."))


async def collect_outbox(agent_id: str, outbox: str, *, chat_id: str | None = None,
                         project_id: str | None = None) -> list[dict]:
    """Забирает файлы из outbox агента в библиотеку (source=agent).

    Агенту в промте велено класть готовые файлы в свой outbox; после обмена
    приложение переносит их сюда и прикладывает к ответу. Файл читается и
    удаляется; не удалившийся (нет прав) — пропускается и больше не дублируется
    только за счёт удаления, поэтому неудаляемый файл честно оставляем с
    предупреждением в логе.
    """
    root = Path(outbox)
    if not root.is_dir():
        return []
    cards = []
    skipped: list[str] = []
    for path in sorted(root.iterdir()):
        if not path.is_file() or path.name.startswith("."):
            continue

        async def _stream(p=path):
            with p.open("rb") as fh:
                while chunk := fh.read(1 << 20):
                    yield chunk

        import mimetypes
        mime = mimetypes.guess_type(path.name)[0] or ""
        try:
            card = await save_stream(_stream(), filename=path.name, mime=mime,
                                     chat_id=chat_id, project_id=project_id,
                                     source="agent")
        except (ValueError, OSError) as exc:
            # Нечитаемый файл (dsh пишет 0600 от своего uid — найдено 04.09.2026)
            # не должен ронять обмен: ответ агента уже получен. Файл остаётся
            # в outbox, факт называется в ветке через skipped.
            log.warning("outbox %s: файл %s не принят: %s", agent_id, path.name, exc)
            skipped.append(f"{path.name} — {exc.strerror or exc}" if isinstance(exc, OSError)
                           else f"{path.name} — {exc}")
            continue
        try:
            path.unlink()
        except OSError as exc:
            log.warning("outbox %s: файл %s принят, но не удалён: %s",
                        agent_id, path.name, exc)
        cards.append(card)
        # Экран F: файл агента встаёт в очередь утверждения (сбой не роняет обмен)
        await approvals.submit(card["id"], card["title"], card["category"],
                               agent_id, chat_id=chat_id, project_id=project_id)
    if skipped:
        cards.append({"skipped": skipped})
    return cards


async def soft_delete(file_id: str) -> bool:
    """Карточка помечается удалённой, файл с диска убирается сразу.

    Мягкое удаление — чтобы сообщение в чате, к которому файл был прикреплён,
    осталось честным: видно, что файл был и что его убрали.
    """
    row = await db.fetchrow(
        """update library_files set deleted_at = now()
           where id = $1 and deleted_at is null
           returning category, stored_name""",
        file_id,
    )
    if row is None:
        return False
    path_of(row["category"], row["stored_name"]).unlink(missing_ok=True)
    return True
