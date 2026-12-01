"""Библиотека — двухпанельный файловый менеджер по белому списку корней
(партия Б конверта владельца 08.09.2026).

Весь сервер сюда не входит: корни перечислены в ROOTS, всё вне них недоступно.
Каждый путь проходит realpath-проверку у своего бэкенда; symlink, ведущий наружу,
и `..` — отказ, и отказ попадает в журнал (file_journal).

Два бэкенда:
  * HostFS — папки, которыми владеет пользователь приложения (ubuntu) или где у
    него есть права ACL: сдачи агентов (OUTBOX_DIR), корзина;
  * ContainerFS — папки внутри томов агентов: операции идут `docker exec -u <uid>`
    под тем же пользователем, что владеет папками (hermes = 10000, dsh = node
    1000). Ни root, ни chown, ни chmod томов. Канон читается тем же путём через
    контейнер hermes, где канон смонтирован read-only, — «только чтение»
    держит ядро, а не интерфейс (на хосте клон принадлежит ubuntu и нужен
    git pull кнопке «Обновить из канона»).

Выполнения файлов нет, терминала нет: набор команд внутри контейнера — find,
realpath, cat, mkdir, mv, cp, rm, tar; имена передаются позиционными
параметрами `sh -c '… "$1"' sh <имя>`, в строку команды не подставляются.

Удаление — всегда в корзину (FILES_TRASH_DIR, 30 дней), оттуда можно
восстановить. Правка текста — в записываемых корнях, предыдущее содержимое
сохраняется версией (.trash/versions). Загрузка — с проверкой типа по
содержимому (`file --mime-type`), исполняемые файлы не принимаются.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import db
from .config import (AGENTS_DIR, CANON_DIR, FILES_MAX_BYTES, FILES_TEXT_MAX_BYTES,
                     FILES_TRASH_DAYS, FILES_TRASH_DIR, OUTBOX_DIR)

log = logging.getLogger("orchestrator.files")


class FilesError(RuntimeError):
    """Отказ по нашей причине: вне корня, нет прав, неверная операция."""

    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


class Denied(FilesError):
    """Попытка выйти за корень — отдельный класс, чтобы журнал отличал её от прочего."""

    def __init__(self, msg: str):
        super().__init__(msg, 403)


# ------------------------------------------------------------------ корни

@dataclass(frozen=True)
class Root:
    id: str
    title: str
    kind: str                 # host | container | trash
    base: str                 # путь базы: на хосте или внутри контейнера
    writable: bool
    note: str = ""
    container: str | None = None
    user: str | None = None
    subtrees: tuple[tuple[str, str], ...] = ()   # (относительный путь, подпись) — виртуальный верх
    host_base: str | None = None                  # тот же том с хоста (для справки)


def _hermes_subtrees() -> tuple[tuple[str, str], ...]:
    from . import agents
    out = []
    for a in agents.catalogue():
        if a["wrapper"] == "hermes" and a.get("profile"):
            out.append((f"profiles/{a['profile']}/workspace", f"{a['title']} — workspace"))
    out.append(("kanban", "kanban — карточки и вложения"))
    return tuple(out)


def roots() -> dict[str, Root]:
    return {
        "canon": Root("canon", "Канон", "container", str(CANON_DIR), False,
                      "правится на ПК и через git; здесь только чтение (том смонтирован read-only)",
                      container="hermes", user="hermes", host_base=str(CANON_DIR)),
        "hermes": Root("hermes", "Hermes — рабочие папки", "container", "/opt/data", True,
                       "workspace каждого бота и доска kanban; операции под пользователем hermes",
                       container="hermes", user="hermes", subtrees=_hermes_subtrees(),
                       host_base=str(AGENTS_DIR / "hermes")),
        "dsh": Root("dsh", "Миша Deep — dsh", "container", "/data", True,
                    "рабочая папка и outbox оболочки; операции под пользователем node",
                    container="dsh", user="node",
                    subtrees=(("workspace", "workspace — рабочая папка"), ("outbox", "outbox — сдачи")),
                    host_base=str(AGENTS_DIR / "dsh")),
        "outbox": Root("outbox", "Сдачи агентов", "host", str(OUTBOX_DIR), True,
                       "outbox бригады Hermes: файлы, которые агенты сдают приложению"),
        "trash": Root("trash", "Корзина", "trash", str(FILES_TRASH_DIR), True,
                      f"удалённое хранится {FILES_TRASH_DAYS} дней, можно восстановить"),
    }


def root(root_id: str) -> Root:
    r = roots().get(root_id)
    if r is None:
        raise FilesError(f"корня «{root_id}» нет в белом списке", 404)
    return r


# ------------------------------------------------------------- пути

_BAD_NAME = re.compile(r"[\x00-\x1f/\\]")


def norm_rel(path: str) -> str:
    """Относительный путь внутри корня: без «..», без ведущего «/», без пустых сегментов."""
    parts = []
    for seg in (path or "").replace("\\", "/").split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            raise Denied("«..» в пути — выход за корень запрещён")
        if _BAD_NAME.search(seg):
            raise FilesError("недопустимые символы в имени")
        parts.append(seg)
    return "/".join(parts)


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not name or name in (".", "..") or _BAD_NAME.search(name):
        raise FilesError("имя пустое или с недопустимыми символами")
    return name


def _in_subtree(r: Root, rel: str) -> bool:
    if not r.subtrees:
        return True
    return any(rel == sub or rel.startswith(sub + "/") for sub, _ in r.subtrees)


def _virtual_top(r: Root, rel: str) -> list[dict] | None:
    """Верх корня с подпапками-белым-списком (hermes, dsh): виртуальные записи."""
    if not r.subtrees:
        return None
    if rel == "":
        return [{"name": sub, "title": title, "type": "dir", "size": None, "mtime": None,
                 "virtual": True} for sub, title in r.subtrees]
    # промежуточный уровень (profiles, profiles/<id>) — показываем только путь к разрешённому
    kids = []
    for sub, title in r.subtrees:
        if sub.startswith(rel + "/"):
            nxt = sub[len(rel) + 1:].split("/")[0]
            if nxt not in [k["name"] for k in kids]:
                kids.append({"name": nxt, "title": None, "type": "dir", "size": None,
                             "mtime": None, "virtual": True})
    return kids if kids else None


# ------------------------------------------------------------ хост

class HostFS:
    def __init__(self, r: Root):
        self.r = r
        self.base = os.path.realpath(r.base)

    def resolve(self, rel: str, must_exist: bool = True) -> str:
        rel = norm_rel(rel)
        full = os.path.join(self.base, rel) if rel else self.base
        real = os.path.realpath(full)
        if real != self.base and not real.startswith(self.base + os.sep):
            raise Denied(f"«{rel}» ведёт за пределы корня «{self.r.title}» (symlink)")
        if must_exist and not os.path.lexists(full):
            raise FilesError(f"«{rel}» нет", 404)
        return full

    async def list(self, rel: str) -> list[dict]:
        full = self.resolve(rel)
        if not os.path.isdir(full):
            raise FilesError("это не папка")
        out = []
        with os.scandir(full) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                    is_link = e.is_symlink()
                    kind = "dir" if e.is_dir(follow_symlinks=True) else "file"
                except OSError:
                    continue
                out.append({"name": e.name, "type": kind, "link": is_link,
                            "size": None if kind == "dir" else st.st_size,
                            "mtime": int(st.st_mtime)})
        return out

    async def stat(self, rel: str) -> dict:
        full = self.resolve(rel)
        st = os.stat(full)
        return {"type": "dir" if os.path.isdir(full) else "file", "size": st.st_size,
                "mtime": int(st.st_mtime)}

    async def read(self, rel: str) -> bytes:
        full = self.resolve(rel)
        if os.path.isdir(full):
            raise FilesError("это папка")
        return await asyncio.to_thread(Path(full).read_bytes)

    async def write(self, rel: str, data: bytes) -> None:
        full = self.resolve(rel, must_exist=False)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        await asyncio.to_thread(Path(full).write_bytes, data)

    async def mkdir(self, rel: str) -> None:
        full = self.resolve(rel, must_exist=False)
        os.makedirs(full, exist_ok=True)

    async def move(self, rel: str, dst_rel: str) -> None:
        src = self.resolve(rel)
        dst = self.resolve(dst_rel, must_exist=False)
        if os.path.lexists(dst):
            raise FilesError("в папке назначения уже есть файл с таким именем", 409)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        await asyncio.to_thread(shutil.move, src, dst)

    async def export_tar(self, rel: str) -> bytes:
        full = self.resolve(rel)
        buf = io.BytesIO()

        def pack():
            with tarfile.open(fileobj=buf, mode="w") as tar:
                tar.add(full, arcname=os.path.basename(full), recursive=True)
        await asyncio.to_thread(pack)
        return buf.getvalue()

    async def import_tar(self, dst_dir_rel: str, data: bytes) -> None:
        full = self.resolve(dst_dir_rel)

        def unpack():
            with tarfile.open(fileobj=io.BytesIO(data), mode="r") as tar:
                for m in tar.getmembers():
                    if m.name.startswith("/") or ".." in PurePosixPath(m.name).parts or m.issym() or m.islnk():
                        raise Denied("архив содержит путь наружу или ссылку")
                tar.extractall(full)
        await asyncio.to_thread(unpack)

    async def remove(self, rel: str) -> None:
        full = self.resolve(rel)
        if os.path.isdir(full) and not os.path.islink(full):
            await asyncio.to_thread(shutil.rmtree, full)
        else:
            os.unlink(full)


# ------------------------------------------------------- контейнер

_exec_slots = asyncio.Semaphore(4)


class ContainerFS:
    """Операции под пользователем агента внутри его контейнера."""

    def __init__(self, r: Root):
        self.r = r
        self.base = r.base.rstrip("/")

    async def _run(self, script: str, *args: str, stdin: bytes | None = None,
                   timeout: int = 60) -> tuple[int, bytes, str]:
        argv = ["docker", "exec"]
        if stdin is not None:
            argv.append("-i")
        argv += ["-u", self.r.user, self.r.container, "sh", "-c", script, "sh", *args]
        async with _exec_slots:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise FilesError(f"контейнер {self.r.container} не ответил за {timeout} с", 504)
        return proc.returncode or 0, out, err.decode("utf-8", "replace").strip()

    def _full(self, rel: str) -> str:
        rel = norm_rel(rel)
        if not _in_subtree(self.r, rel) and _virtual_top(self.r, rel) is None:
            raise Denied(f"«{rel}» вне разрешённых папок корня «{self.r.title}»")
        return f"{self.base}/{rel}" if rel else self.base

    async def resolve(self, rel: str, must_exist: bool = True) -> str:
        """realpath внутри контейнера: должен остаться под базой и в разрешённой подпапке."""
        full = self._full(rel)
        code, out, err = await self._run('realpath -e -- "$1" 2>/dev/null || realpath -m -- "$1"', full)
        real = out.decode("utf-8", "replace").strip()
        if code != 0 or not real:
            raise FilesError(f"путь не разрешился: {err or 'нет ответа'}", 404)
        if real != self.base and not real.startswith(self.base + "/"):
            raise Denied(f"«{rel}» ведёт за пределы корня «{self.r.title}» (symlink → {real})")
        real_rel = real[len(self.base):].lstrip("/")
        if real_rel and not _in_subtree(self.r, real_rel) and _virtual_top(self.r, real_rel) is None:
            raise Denied(f"«{rel}» через ссылку выходит из разрешённых папок ({real})")
        if must_exist:
            code, _, _ = await self._run('test -e "$1"', full)
            if code != 0:
                raise FilesError(f"«{rel}» нет", 404)
        return full

    async def list(self, rel: str) -> list[dict]:
        rel_n = norm_rel(rel)
        virt = _virtual_top(self.r, rel_n)
        if virt is not None and not _in_subtree(self.r, rel_n):
            return virt
        full = await self.resolve(rel_n)
        code, out, err = await self._run(
            r'find "$1" -mindepth 1 -maxdepth 1 -printf "%y\t%s\t%T@\t%f\n"', full)
        if code != 0:
            raise FilesError(f"не прочиталось: {err}", 404)
        items = []
        for line in out.decode("utf-8", "replace").splitlines():
            parts = line.split("\t", 3)
            if len(parts) < 4:
                continue
            kind, size, mtime, name = parts
            items.append({"name": name, "type": "dir" if kind == "d" else "file",
                          "link": kind == "l", "size": None if kind == "d" else int(size),
                          "mtime": int(float(mtime))})
        return items

    async def stat(self, rel: str) -> dict:
        full = await self.resolve(rel)
        # --printf, не -c: только он раскрывает \t (GNU coreutils)
        code, out, err = await self._run(r'stat --printf "%F\t%s\t%Y" -- "$1"', full)
        parts = out.decode("utf-8", "replace").strip().split("\t")
        if code != 0 or len(parts) != 3:
            raise FilesError(f"stat не удался: {err or out[:80]!r}", 404)
        kind, size, mtime = parts
        return {"type": "dir" if kind == "directory" else "file", "size": int(size), "mtime": int(mtime)}

    async def read(self, rel: str) -> bytes:
        full = await self.resolve(rel)
        code, out, err = await self._run('test -d "$1" && exit 3; cat -- "$1"', full, timeout=300)
        if code == 3:
            raise FilesError("это папка")
        if code != 0:
            raise FilesError(f"не прочиталось: {err}", 404)
        return out

    async def write(self, rel: str, data: bytes) -> None:
        if not self.r.writable:
            raise FilesError("корень только для чтения", 403)
        full = await self.resolve(rel, must_exist=False)
        await self.resolve(os.path.dirname(rel) or "", must_exist=True)
        code, _, err = await self._run('cat > "$1"', full, stdin=data, timeout=300)
        if code != 0:
            raise FilesError(f"не записалось: {err}")

    async def mkdir(self, rel: str) -> None:
        full = await self.resolve(rel, must_exist=False)
        code, _, err = await self._run('mkdir -p -- "$1"', full)
        if code != 0:
            raise FilesError(f"папка не создалась: {err}")

    async def move(self, rel: str, dst_rel: str) -> None:
        src = await self.resolve(rel)
        dst = await self.resolve(dst_rel, must_exist=False)
        code, _, err = await self._run(
            'test -e "$2" && exit 4; mkdir -p -- "$(dirname -- "$2")" && mv -- "$1" "$2"', src, dst)
        if code == 4:
            raise FilesError("в папке назначения уже есть файл с таким именем", 409)
        if code != 0:
            raise FilesError(f"не переместилось: {err}")

    async def export_tar(self, rel: str) -> bytes:
        full = await self.resolve(rel)
        code, out, err = await self._run(
            'tar -C "$(dirname -- "$1")" -cf - -- "$(basename -- "$1")"', full, timeout=600)
        if code != 0:
            raise FilesError(f"не собралось: {err}")
        return out

    async def import_tar(self, dst_dir_rel: str, data: bytes) -> None:
        full = await self.resolve(dst_dir_rel)
        code, _, err = await self._run('tar -C "$1" -xf - --no-same-owner --no-overwrite-dir', full,
                                       stdin=data, timeout=600)
        if code != 0:
            raise FilesError(f"не распаковалось: {err}")

    async def remove(self, rel: str) -> None:
        full = await self.resolve(rel)
        if full == self.base or any(full == f"{self.base}/{sub}" for sub, _ in self.r.subtrees):
            raise FilesError("корневую папку удалять нельзя", 403)
        code, _, err = await self._run('rm -rf -- "$1"', full, timeout=300)
        if code != 0:
            raise FilesError(f"не удалилось: {err}")


def backend(r: Root):
    return ContainerFS(r) if r.kind == "container" else HostFS(r)


# ------------------------------------------------------------ журнал

async def journal(who: str, op: str, *, src: tuple[str, str] | None = None,
                  dst: tuple[str, str] | None = None, ok: bool = True,
                  detail: str | None = None, size: int | None = None) -> None:
    try:
        await db.execute(
            """insert into file_journal (who, op, src_root, src_path, dst_root, dst_path, ok, detail, size_bytes)
               values ($1, $2, $3, $4, $5, $6, $7, $8, $9)""",
            who, op, src[0] if src else None, src[1] if src else None,
            dst[0] if dst else None, dst[1] if dst else None, ok, (detail or "")[:500] or None, size,
        )
    except Exception as exc:
        log.warning("file_journal не записан: %s", exc)
    (log.info if ok else log.warning)(
        "файлы: %s %s %s%s%s", who, op, f"{src[0]}:{src[1]}" if src else "",
        f" → {dst[0]}:{dst[1]}" if dst else "", "" if ok else f" — ОТКАЗ: {detail}")


async def journal_rows(limit: int = 200) -> list[dict]:
    rows = await db.fetch("select * from file_journal order by at desc limit $1", limit)
    return [dict(r) for r in rows]


# ------------------------------------------------------------ корзина

def _trash_items_dir() -> Path:
    d = FILES_TRASH_DIR / "items"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _versions_dir() -> Path:
    d = FILES_TRASH_DIR / "versions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def purge_trash() -> int:
    """Старше FILES_TRASH_DAYS — удаляется насовсем. Зовётся лениво: при
    просмотре корзины и на старте; фонового цикла нет."""
    cutoff = time.time() - FILES_TRASH_DAYS * 86400
    n = 0
    items = FILES_TRASH_DIR / "items"
    if not items.is_dir():
        return 0
    for d in items.iterdir():
        meta = d / "meta.json"
        try:
            m = json.loads(meta.read_text()) if meta.is_file() else {}
            if float(m.get("deleted_ts") or d.stat().st_mtime) < cutoff:
                shutil.rmtree(d)
                n += 1
        except OSError:
            continue
    return n


def _trash_meta(item_dir: Path) -> dict | None:
    meta = item_dir / "meta.json"
    if not meta.is_file():
        return None
    try:
        m = json.loads(meta.read_text())
    except (OSError, ValueError):
        return None
    m["id"] = item_dir.name
    payload = item_dir / "payload" / m.get("name", "")
    m["size"] = _du(payload) if payload.exists() else 0
    m["expires_at"] = (dt.datetime.fromtimestamp(m.get("deleted_ts", 0), dt.timezone.utc)
                       + dt.timedelta(days=FILES_TRASH_DAYS)).isoformat()
    return m


def _du(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    total = 0
    for f in p.rglob("*"):
        if f.is_file():
            total += f.stat().st_size
    return total


async def list_trash() -> list[dict]:
    purge_trash()
    out = []
    for d in sorted(_trash_items_dir().iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        m = _trash_meta(d)
        if m:
            out.append(m)
    return out


async def delete_to_trash(who: str, root_id: str, rel: str) -> dict:
    r = root(root_id)
    if not r.writable or r.kind == "trash":
        raise FilesError("в этом корне удалять нельзя", 403)
    fs = backend(r)
    rel = norm_rel(rel)
    name = os.path.basename(rel)
    if not name:
        raise FilesError("корень удалять нельзя", 403)
    st = await fs.stat(rel)
    item = _trash_items_dir() / uuid.uuid4().hex
    payload = item / "payload"
    payload.mkdir(parents=True)
    if r.kind == "host":
        await asyncio.to_thread(shutil.move, fs.resolve(rel), str(payload / name))
    else:
        data = await fs.export_tar(rel)
        await HostFS(Root("tmp", "tmp", "host", str(payload), True)).import_tar("", data)
        await fs.remove(rel)
    meta = {"name": name, "type": st["type"], "origin_root": root_id, "origin_path": rel,
            "deleted_by": who, "deleted_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "deleted_ts": time.time()}
    (item / "meta.json").write_text(json.dumps(meta, ensure_ascii=False))
    await journal(who, "delete", src=(root_id, rel), dst=("trash", item.name), size=st.get("size"))
    return {**meta, "id": item.name}


async def restore_from_trash(who: str, item_id: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{32}", item_id or ""):
        raise FilesError("нет такого элемента корзины", 404)
    item = _trash_items_dir() / item_id
    m = _trash_meta(item)
    if not m:
        raise FilesError("нет такого элемента корзины", 404)
    r = root(m["origin_root"])
    fs = backend(r)
    rel = m["origin_path"]
    parent = os.path.dirname(rel)
    # место занято — восстанавливаем рядом с пометкой
    try:
        await fs.stat(rel)
        stem, ext = os.path.splitext(m["name"])
        rel = os.path.join(parent, f"{stem} (восстановлено){ext}") if parent else f"{stem} (восстановлено){ext}"
    except FilesError:
        pass
    src = item / "payload" / m["name"]
    if r.kind == "host":
        dst = fs.resolve(rel, must_exist=False)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        await asyncio.to_thread(shutil.move, str(src), dst)
    else:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            tar.add(str(src), arcname=os.path.basename(rel), recursive=True)
        await fs.mkdir(parent) if parent else None
        await fs.import_tar(parent, buf.getvalue())
    shutil.rmtree(item, ignore_errors=True)
    await journal(who, "restore", src=("trash", item_id), dst=(m["origin_root"], rel), size=m.get("size"))
    return {"root": m["origin_root"], "path": rel}


async def purge_trash_item(who: str, item_id: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{32}", item_id or ""):
        raise FilesError("нет такого элемента корзины", 404)
    item = _trash_items_dir() / item_id
    m = _trash_meta(item)
    if not m:
        raise FilesError("нет такого элемента корзины", 404)
    shutil.rmtree(item, ignore_errors=True)
    await journal(who, "purge", src=("trash", item_id), detail=f"{m['origin_root']}:{m['origin_path']}")


# ------------------------------------------------------------ версии

def _version_dir(root_id: str, rel: str) -> Path:
    """Папка версий файла: читаемый хвост пути + стабильный хэш (не hash() —
    он у строк меняется от процесса к процессу, и версии пропадали бы после
    перезапуска)."""
    import hashlib
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", rel)[:150]
    return _versions_dir() / root_id / f"{safe}__{hashlib.sha1(rel.encode('utf-8')).hexdigest()[:10]}"


async def versions(root_id: str, rel: str) -> list[dict]:
    d = _version_dir(root_id, norm_rel(rel))
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.iterdir(), reverse=True):
        if f.suffix == ".json":
            continue
        try:
            m = json.loads((f.with_suffix(".json")).read_text())
        except (OSError, ValueError):
            m = {}
        out.append({"id": f.name, "at": m.get("at"), "who": m.get("who"), "size": f.stat().st_size})
    return out[:50]


async def version_text(root_id: str, rel: str, version_id: str) -> str:
    if not re.fullmatch(r"[0-9]{14}\.txt", version_id or ""):
        raise FilesError("нет такой версии", 404)
    f = _version_dir(root_id, norm_rel(rel)) / version_id
    if not f.is_file():
        raise FilesError("нет такой версии", 404)
    return f.read_text(encoding="utf-8", errors="replace")


def _save_version(root_id: str, rel: str, data: bytes, who: str) -> None:
    d = _version_dir(root_id, rel)
    d.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S")
    (d / f"{stamp}.txt").write_bytes(data)
    (d / f"{stamp}.json").write_text(json.dumps(
        {"at": dt.datetime.now(dt.timezone.utc).isoformat(), "who": who}, ensure_ascii=False))
    # не больше 50 версий на файл
    files = sorted(p for p in d.iterdir() if p.suffix == ".txt")
    for old in files[:-50]:
        old.unlink(missing_ok=True)
        old.with_suffix(".json").unlink(missing_ok=True)


# ------------------------------------------------------- тип файла

_EXEC_MIMES = {"application/x-executable", "application/x-sharedlib", "application/x-dosexec",
               "application/x-mach-binary", "application/x-pie-executable", "application/x-msdownload",
               "application/vnd.microsoft.portable-executable"}


def sniff_mime(head: bytes) -> str:
    """Тип по содержимому: file(1) по первым байтам, не по расширению."""
    try:
        res = subprocess.run(["file", "--mime-type", "-b", "-"], input=head[:65536],
                             capture_output=True, timeout=5)
        mime = res.stdout.decode().strip() or "application/octet-stream"
    except (OSError, subprocess.TimeoutExpired):
        mime = "application/octet-stream"
    return mime


def check_upload_type(head: bytes) -> str:
    mime = sniff_mime(head)
    if mime in _EXEC_MIMES or head.startswith(b"\x7fELF") or head.startswith(b"MZ"):
        raise FilesError(f"исполняемые файлы не принимаются ({mime})", 415)
    return mime


# ------------------------------------------------------- операции

async def listing(root_id: str, rel: str, hidden: bool = False) -> dict:
    r = root(root_id)
    rel = norm_rel(rel)
    if r.kind == "trash":
        items = await list_trash()
        return {"root": root_id, "path": "", "writable": True, "trash": True,
                "items": [{"name": m["name"], "type": m["type"], "size": m["size"], "mtime": int(m["deleted_ts"]),
                           "trash_id": m["id"], "origin_root": m["origin_root"], "origin_path": m["origin_path"],
                           "expires_at": m["expires_at"], "deleted_by": m.get("deleted_by")} for m in items]}
    fs = backend(r)
    items = await fs.list(rel)
    if not hidden:
        items = [i for i in items if not i["name"].startswith(".")]
    items.sort(key=lambda i: (i["type"] != "dir", i["name"].lower()))
    return {"root": root_id, "path": rel, "writable": r.writable, "items": items}


async def read_bytes(root_id: str, rel: str, who: str, op: str = "read") -> tuple[bytes, str]:
    r = root(root_id)
    if r.kind == "trash":
        raise FilesError("из корзины — только восстановить", 400)
    fs = backend(r)
    data = await fs.read(norm_rel(rel))
    mime = sniff_mime(data[:65536])
    await journal(who, op, src=(root_id, norm_rel(rel)), size=len(data), detail=mime)
    return data, mime


async def read_text(root_id: str, rel: str) -> dict:
    r = root(root_id)
    data = await backend(r).read(norm_rel(rel))
    if len(data) > FILES_TEXT_MAX_BYTES:
        raise FilesError(f"файл больше {FILES_TEXT_MAX_BYTES // 1024 // 1024} МБ — как текст не открываю", 413)
    mime = sniff_mime(data[:65536])
    if b"\x00" in data[:8192]:
        raise FilesError(f"это не текст ({mime})", 415)
    return {"text": data.decode("utf-8", errors="replace"), "mime": mime, "size": len(data),
            "writable": r.writable}


async def write_text(who: str, root_id: str, rel: str, text: str) -> dict:
    r = root(root_id)
    if not r.writable or r.kind == "trash":
        raise FilesError("корень только для чтения", 403)
    fs = backend(r)
    rel = norm_rel(rel)
    data = text.encode("utf-8")
    if len(data) > FILES_TEXT_MAX_BYTES:
        raise FilesError("текст слишком большой", 413)
    try:
        old = await fs.read(rel)
        _save_version(root_id, rel, old, who)
    except FilesError:
        old = None
    await fs.write(rel, data)
    await journal(who, "write", src=(root_id, rel), size=len(data),
                  detail="новая версия" if old is not None else "новый файл")
    return {"ok": True, "size": len(data), "versions": await versions(root_id, rel)}


async def upload(who: str, root_id: str, dir_rel: str, name: str, data: bytes) -> dict:
    r = root(root_id)
    if not r.writable or r.kind == "trash":
        raise FilesError("корень только для чтения", 403)
    name = check_name(name)
    if len(data) > FILES_MAX_BYTES:
        raise FilesError(f"файл больше {FILES_MAX_BYTES // 1024 // 1024} МБ", 413)
    mime = check_upload_type(data[:65536])
    fs = backend(r)
    rel = os.path.join(norm_rel(dir_rel), name) if norm_rel(dir_rel) else name
    await fs.write(rel, data)
    await journal(who, "upload", dst=(root_id, rel), size=len(data), detail=mime)
    return {"root": root_id, "path": rel, "size": len(data), "mime": mime}


async def mkdir(who: str, root_id: str, dir_rel: str, name: str) -> dict:
    r = root(root_id)
    if not r.writable or r.kind == "trash":
        raise FilesError("корень только для чтения", 403)
    name = check_name(name)
    rel = os.path.join(norm_rel(dir_rel), name) if norm_rel(dir_rel) else name
    await backend(r).mkdir(rel)
    await journal(who, "mkdir", dst=(root_id, rel))
    return {"root": root_id, "path": rel}


async def rename(who: str, root_id: str, rel: str, new_name: str) -> dict:
    r = root(root_id)
    if not r.writable or r.kind == "trash":
        raise FilesError("корень только для чтения", 403)
    rel = norm_rel(rel)
    new_name = check_name(new_name)
    dst = os.path.join(os.path.dirname(rel), new_name) if os.path.dirname(rel) else new_name
    await backend(r).move(rel, dst)
    await journal(who, "rename", src=(root_id, rel), dst=(root_id, dst))
    return {"root": root_id, "path": dst}


async def transfer(who: str, op: str, src_root: str, src_rel: str, dst_root: str, dst_dir: str) -> dict:
    """copy | move между панелями: внутри корня — mv/cp, между корнями — tar-поток."""
    if op not in ("copy", "move"):
        raise FilesError("операция — copy или move")
    rs, rd = root(src_root), root(dst_root)
    if rs.kind == "trash" or rd.kind == "trash":
        raise FilesError("с корзиной — только восстановление", 400)
    if not rd.writable or (op == "move" and not rs.writable):
        raise FilesError("корень назначения (или источник при переносе) только для чтения", 403)
    src_rel = norm_rel(src_rel)
    dst_dir = norm_rel(dst_dir)
    name = os.path.basename(src_rel)
    if not name:
        raise FilesError("корень копировать нельзя")
    dst_rel = os.path.join(dst_dir, name) if dst_dir else name
    if src_root == dst_root and (dst_rel == src_rel or dst_rel.startswith(src_rel + "/")):
        raise FilesError("нельзя копировать папку внутрь самой себя")
    fs_s, fs_d = backend(rs), backend(rd)
    st = await fs_s.stat(src_rel)
    try:
        await fs_d.stat(dst_rel)
        raise FilesError("в папке назначения уже есть файл с таким именем", 409)
    except FilesError as exc:
        if exc.status != 404:
            raise
    if src_root == dst_root and op == "move":
        await fs_s.move(src_rel, dst_rel)
    else:
        data = await fs_s.export_tar(src_rel)
        await fs_d.import_tar(dst_dir, data)
        if op == "move":
            await fs_s.remove(src_rel)
    await journal(who, op, src=(src_root, src_rel), dst=(dst_root, dst_rel), size=st.get("size"))
    return {"root": dst_root, "path": dst_rel}


async def roots_payload() -> dict:
    out = []
    for r in roots().values():
        out.append({"id": r.id, "title": r.title, "note": r.note, "writable": r.writable,
                    "kind": r.kind, "host_base": r.host_base or r.base, "user": r.user,
                    "container": r.container, "subtrees": [{"path": p, "title": t} for p, t in r.subtrees]})
    return {"items": out, "trash_days": FILES_TRASH_DAYS, "max_bytes": FILES_MAX_BYTES}
