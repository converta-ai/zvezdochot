"""Модели Арчи — позиции внутри его карточки (§3 конверта владельца 07.09.2026).

Общего экрана «Слоты моделей» больше нет. Что осталось и что взамен:
  primary  — Claude Code по подписке Max: fable | opus | sonnet, уходит в
             `claude -p --model`;
  alt      — одна модель шлюза LiteLLM из живого /model/info; включается явным
             переключателем (enabled). Включена — Claude Code ходит в LiteLLM
             (ANTHROPIC_BASE_URL → шлюз, ключ vkey_orchestrator, тег orchestrator);
  fallback — резерв моста при исчерпанном лимите подписки (прежний FALLBACK_MODEL);
  gen_image / gen_video / gen_audio — генераторные модели для будущих пайплайнов
             медиа; пусто = «не назначено», и это честное состояние. Позиции живут,
             потому что выбор модели под медиа принадлежит владельцу, а не коду
             пайплайна (решение 07.09).

Каждое изменение поднимает version; в журнал вызова уходит снапшот: позиция,
её версия, фактическая модель (как раньше слот → версия → модель). Меняется
только с панели владельца (/api/*, Access) — маршрута /agent/* для этого нет.
"""
from __future__ import annotations

from . import db, models
from .config import ARCHIE_CLAUDE_MODELS, FALLBACK_MODEL

ORDER = ("primary", "alt", "fallback", "gen_image", "gen_video", "gen_audio")

# Модальность шлюза, из которой выбирается позиция (mode в /model/info).
MODES = {
    "alt": ("chat",),
    "fallback": ("chat",),
    "gen_image": ("image_generation",),
    "gen_video": ("video_generation",),
    "gen_audio": ("audio_speech",),
}

_CLAUDE_IDS = {mid for mid, _ in ARCHIE_CLAUDE_MODELS}


async def rows() -> list[dict]:
    out = await db.fetch(
        """select position, title, value, enabled, version, updated_at
           from archie_models order by array_position($1::text[], position)""",
        list(ORDER),
    )
    return [dict(r) for r in out]


async def get(position: str) -> dict | None:
    row = await db.fetchrow(
        "select position, title, value, enabled, version, updated_at from archie_models "
        "where position = $1", position)
    return dict(row) if row else None


async def route() -> dict:
    """Куда идёт следующий вызов Арчи. Считается перед открытием записи журнала,
    чтобы позиция и версия легли в неё до запуска."""
    by = {r["position"]: r for r in await rows()}
    primary = by.get("primary") or {}
    alt = by.get("alt") or {}
    fb = by.get("fallback") or {}
    claude_model = primary.get("value") if primary.get("value") in _CLAUDE_IDS else "fable"
    if alt.get("enabled") and alt.get("value"):
        return {"position": "alt", "version": alt["version"], "via_litellm": True,
                "model": alt["value"], "claude_model": alt["value"],
                "fallback": {"model": fb.get("value") or FALLBACK_MODEL,
                             "version": fb.get("version")}}
    return {"position": "primary", "version": primary.get("version"), "via_litellm": False,
            "model": f"claude-code/{claude_model}", "claude_model": claude_model,
            "fallback": {"model": fb.get("value") or FALLBACK_MODEL,
                         "version": fb.get("version")}}


async def set_position(position: str, value: str | None, enabled: bool | None) -> dict:
    """Настройка (админ — владелец). Значения проверяются живьём: primary — по
    списку алиасов Claude Code, остальные — по /model/info шлюза и модальности.
    Пустое значение допустимо у генераторных и у альтернативы (тогда она
    выключается); у резерва пустого быть не может — резерв, который не
    работает, не резерв."""
    if position not in ORDER:
        raise LookupError(f"позиции «{position}» нет")
    cur = await get(position)
    if cur is None:
        raise LookupError(f"позиции «{position}» нет")
    value = (value or "").strip() or None
    if position == "primary":
        if value not in _CLAUDE_IDS:
            raise ValueError("основная модель — одна из: " + ", ".join(sorted(_CLAUDE_IDS)))
        enabled = True
    else:
        if value is not None:
            live = {m["id"]: m for m in await models.model_info_catalogue(force=True)}
            m = live.get(value)
            if m is None:
                raise ValueError(f"модели «{value}» нет в /model/info LiteLLM")
            if m.get("mode") not in MODES[position]:
                raise ValueError(f"«{value}» — режим {m.get('mode')}, а позиции нужен "
                                 + "/".join(MODES[position]))
        elif position == "fallback":
            raise ValueError("резерв моста не может быть пустым")
        if position == "alt":
            enabled = bool(enabled) and value is not None
        else:
            enabled = True
    row = await db.fetchrow(
        """update archie_models
           set value = $2, enabled = $3, version = version + 1, updated_at = now()
           where position = $1
           returning position, title, value, enabled, version, updated_at""",
        position, value, enabled,
    )
    return dict(row)


async def gateway_catalogue() -> dict:
    """Живой каталог шлюза, разложенный по модальностям позиций."""
    live = await models.model_info_catalogue()
    out: dict[str, list[dict]] = {p: [] for p in MODES}
    for m in live:
        for p, modes_ in MODES.items():
            if m.get("mode") in modes_:
                out[p].append(m)
    return out
