"""Режим ветки Plan / Act (чат v1.5, решение владельца 04.09.2026).

Тексты префиксов живут в prompts/_shared/modes.md — их правят без правки кода.
Файл перечитывается по времени изменения. Тумблер, за которым нет текста, —
дефект по правилу «без заглушек» (CONTRIBUTING.md), поэтому отсутствие блока в файле даёт ошибку обмена,
а не тихий обмен «без режима».
"""
from __future__ import annotations

import re

from .config import PROMPTS_DIR

MODES = ("plan", "act")
TITLES = {"plan": "План", "act": "Действие"}

_FILE = PROMPTS_DIR / "_shared" / "modes.md"
_HEADING = re.compile(r"^##\s+([a-z]+)\s*$")
_cache: tuple[float, dict[str, str]] | None = None


def _blocks() -> dict[str, str]:
    global _cache
    mtime = _FILE.stat().st_mtime          # нет файла — OSError наружу, честно
    if _cache and _cache[0] == mtime:
        return _cache[1]
    out: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for line in _FILE.read_text(encoding="utf-8").splitlines():
        m = _HEADING.match(line)
        if m:
            if current:
                out[current] = "\n".join(buf).strip()
            current, buf = m.group(1), []
        elif current is not None:
            buf.append(line)
    if current:
        out[current] = "\n".join(buf).strip()
    _cache = (mtime, out)
    return out


def prefix(mode: str | None) -> str:
    """Блок РЕЖИМ ВЕТКИ для промта; пусто, если режим выключен."""
    if not mode:
        return ""
    if mode not in MODES:
        raise ValueError(f"неизвестный режим ветки «{mode}»")
    text = _blocks().get(mode)
    if not text:
        raise RuntimeError(f"в {_FILE} нет блока «## {mode}» — режим не может быть передан агенту")
    return text
