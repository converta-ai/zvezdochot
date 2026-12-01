"""Живой каталог моделей шлюза LiteLLM — /model/info.

Единственный источник для выбора моделей в приложении (позиции Арчи —
archie.py, динамический оверлей dsh — runners.py). Своего справочника
моделей у приложения нет. Слоты моделей (модели 009/011/014) сняты 07.09.2026
вместе с общим экраном «Слоты моделей» — таблица model_slots помечена
устаревшей и не читается.
"""
from __future__ import annotations

import time

import httpx

from .config import LITELLM_URL, secret

# Режимы LiteLLM, которым нечего делать в выборе: это не модели, с которыми
# разговаривают или которыми генерируют материал.
_HIDDEN_MODES = {"embedding", "rerank", "realtime", "audio_transcription"}

_info_cache: tuple[float, list[dict]] | None = None
_INFO_TTL_S = 60


async def model_info_catalogue(force: bool = False) -> list[dict]:
    """Живой список моделей шлюза из /model/info.

    id — model_name, ровно тот идентификатор, которым модель вызывается через
    LiteLLM; он же уходит в журнал как фактическая модель. У алиасов config.yaml
    рядом отдаётся resolves_to — что реально стоит за именем.

    free — только по надёжным признакам: «free» в имени модели или явное
    model_info.free в config.yaml. Нулевой тариф за токены признаком НЕ является:
    LiteLLM отдаёт нули и для «цена не задана» (кастомные алиасы), и для
    генераторов с тарифом не за токены (veo, imagen). Сомнение = платная.
    """
    global _info_cache
    now = time.monotonic()
    if not force and _info_cache and now - _info_cache[0] < _INFO_TTL_S:
        return _info_cache[1]

    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            f"{LITELLM_URL}/model/info",
            headers={"Authorization": f"Bearer {secret('vkey_orchestrator')}"},
        )
    resp.raise_for_status()

    def per_m(cost) -> float | None:
        """Цена за 1M токенов из тарифа за токен; 0 и пусто — «не задана»."""
        try:
            return round(float(cost) * 1_000_000, 4) if cost else None
        except (TypeError, ValueError):
            return None

    items: list[dict] = []
    seen: set[str] = set()
    for m in resp.json().get("data", []):
        mid = m.get("model_name") or ""
        info = m.get("model_info") or {}
        mode = info.get("mode")
        if not mid or mid in seen or mode in _HIDDEN_MODES:
            continue
        seen.add(mid)
        underlying = (m.get("litellm_params") or {}).get("model") or ""
        names = f"{mid} {underlying}".lower()
        items.append({
            "id": mid,
            "resolves_to": underlying if underlying != mid else None,
            "mode": mode or "chat",
            "free": bool(info.get("free")) or "free" in names,
            "in_per_m": per_m(info.get("input_cost_per_token")),
            "out_per_m": per_m(info.get("output_cost_per_token")),
        })
    # Алиасы config.yaml (id != underlying) первыми, дальше — по алфавиту.
    items.sort(key=lambda x: (x["resolves_to"] is None, x["id"]))
    _info_cache = (now, items)
    return items
