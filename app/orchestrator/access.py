"""Проверка личности из Cloudflare Access.

Замок — сам Access на маршруте туннеля. Эта проверка вторая: она нужна, чтобы
приложение молчало, если политику однажды снимут с маршрута или маршрут заведут
в обход. Пока team-домен и AUD не заданы в config.py, подпись проверить нечем —
режим объявляется «не настроен» и виден в /health и в check.sh.
"""
from __future__ import annotations

import logging
import time

import httpx
import jwt
from jwt import PyJWKClient

from .config import (
    ACCESS_ALLOWED_EMAILS, ACCESS_AUD, ACCESS_HEADER, ACCESS_TEAM_DOMAIN,
)

log = logging.getLogger("orchestrator.access")

_jwk_client: PyJWKClient | None = None


def configured() -> bool:
    """Team-домена достаточно, чтобы проверять подпись. AUD добавляет строгость."""
    return bool(ACCESS_TEAM_DOMAIN)


def full() -> bool:
    return bool(ACCESS_TEAM_DOMAIN and ACCESS_AUD)


def status() -> dict:
    if not configured():
        return {
            "ok": False,
            "mode": "не настроен",
            "detail": "нет team-домена — подпись Access не проверяется, "
                      "защита держится только на политике Cloudflare",
        }
    if not full():
        return {
            "ok": False,
            "mode": "частичная проверка",
            "detail": f"{ACCESS_TEAM_DOMAIN}: подпись, издатель и почта проверяются, "
                      "AUD не задан — токен, выписанный другому приложению того же "
                      "аккаунта, будет принят",
        }
    return {"ok": True, "mode": "полная проверка", "detail": ACCESS_TEAM_DOMAIN}


class AccessDenied(Exception):
    pass


def _client() -> PyJWKClient:
    global _jwk_client
    if _jwk_client is None:
        _jwk_client = PyJWKClient(
            f"https://{ACCESS_TEAM_DOMAIN}/cdn-cgi/access/certs",
            cache_keys=True, lifespan=3600,
        )
    return _jwk_client


def _diagnose(token: str) -> str:
    """Что можно сказать о токене, не доверяя ему.

    Разбор без проверки подписи — только для сообщения в лог: класс исключения
    сам по себе не отвечает на вопрос «почему», а без ответа чинить нечего.
    Целиком токен не пишем никогда, только его заголовок и три поля.
    """
    bits = []
    try:
        head = jwt.get_unverified_header(token)
        bits.append(f"kid токена={head.get('kid')}")
        bits.append(f"alg={head.get('alg')}")
    except Exception as exc:
        return f"заголовок токена не разобран: {type(exc).__name__}: {exc}"
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
        bits.append(f"iss={claims.get('iss')}")
        bits.append(f"aud={claims.get('aud')}")
        bits.append(f"email={claims.get('email')}")
        exp = claims.get("exp")
        if exp:
            import datetime as _dt
            bits.append("exp=" + _dt.datetime.fromtimestamp(exp, _dt.UTC).isoformat())
    except Exception as exc:
        bits.append(f"тело не разобрано: {type(exc).__name__}")
    try:
        known = [k.key_id for k in _client().get_jwk_set().keys]
        bits.append(f"kid в certs={known}")
    except Exception as exc:
        bits.append(f"certs недоступны: {type(exc).__name__}: {exc}")
    bits.append(f"ждём iss=https://{ACCESS_TEAM_DOMAIN}")
    bits.append(f"ждём aud={ACCESS_AUD or '(не задан)'}")
    return "; ".join(bits)


def identity(token: str | None) -> dict:
    """Возвращает личность из токена. Бросает AccessDenied, если токен не годен."""
    if not configured():
        return {"email": None, "verified": False}
    if not token:
        raise AccessDenied("нет заголовка Cf-Access-Jwt-Assertion")
    try:
        key = _client().get_signing_key_from_jwt(token).key
        # Без AUD проверяем всё остальное: подпись, издателя, срок и почту.
        # Это слабее полной проверки, но несравнимо лучше, чем не проверять вовсе.
        options = {"verify_aud": full()}
        claims = jwt.decode(
            token, key,
            algorithms=["RS256"],
            audience=ACCESS_AUD or None,
            issuer=f"https://{ACCESS_TEAM_DOMAIN}",
            options=options,
        )
    except Exception as exc:
        log.warning("Access отказал: %s: %s | %s",
                    type(exc).__name__, exc, _diagnose(token))
        raise AccessDenied(f"токен не принят: {type(exc).__name__}: {exc}") from exc

    email = (claims.get("email") or "").lower()
    if email not in {e.lower() for e in ACCESS_ALLOWED_EMAILS}:
        # Почта — не секрет, а без неё в логе отказ не отличить от «токен чужой»:
        # 27.08.2026 в списке стояла учётка подписки Claude Code вместо входа в Access.
        log.warning("Access отказал: почта %s не в списке допущенных (в списке: %s)",
                    email or "(пустая)", ", ".join(ACCESS_ALLOWED_EMAILS))
        raise AccessDenied("почта не в списке допущенных")
    return {"email": email, "verified": True, "strict": full()}
