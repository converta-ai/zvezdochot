"""Исходящая почта: черновик → одобрение владельца → отправка с example.com.

Главное правило здесь одно, и оно не договорённость, а код: **письмо клиенту
уходит только из перехода approved → sent, и этот переход делает владелец.**
Отправку выполняет единственная приватная функция `_send_via_cloudflare`, и
зовёт её только `approve_and_send`. Агентские маршруты `/agent/*` доходят до
`create_draft` и не имеют доступа ни к одной из них — это продолжение правила
правила проекта «агенты не пишут людям кроме владельца без его поручения».

Канал — Cloudflare Email Sending, REST (не SMTP: SMTP потребовал бы держать
соединение и пароль, а REST ложится на тот же httpx, что и Telegram). Грабли
REST-варианта, каждая стоит часа: в `from` поле называется `address`, а не
`email` (`email` — форма Workers-биндинга, у нас не он); `reply_to` в
snake_case; потолок сообщения с вложениями — 5 MiB. Ответ приходит видом
`{delivered, permanent_bounces, queued}` — никакого messageId, поэтому в базе
лежит весь ответ целиком, и «дошло ли» читается только из него.

И `html`, и `text` обязательны в каждом письме: часть почтовых клиентов
показывает только текстовую версию, а её отсутствие само по себе поднимает
спам-оценку.

Предохранитель — 20 писем в сутки при плановых пяти. Смысл не в экономии
(3000 писем в месяц входят в тариф), а в том, чтобы ошибка в коде или цикл в
агенте не выпустили сотню писем и не сожгли репутацию домена.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import re
from typing import Any

import httpx

from . import db, notify
from .config import (
    TIMEZONE,
    CF_EMAIL_SEND_URL, MAIL_DAILY_LIMIT, MAIL_FROM_ADDRESS, MAIL_FROM_NAME,
    MAIL_MAX_MESSAGE_BYTES, MAIL_REPLY_TO, MAIL_SEND_TIMEOUT_S, MAIL_SIGNATURE_NAME,
    MAIL_SITE_URL, MAIL_TEMPLATES_DIR, SecretMissing, secret,
)

log = logging.getLogger("orchestrator.outbox")

STATUSES = ("draft", "approved", "sent", "failed", "canceled")

# Проверка адреса намеренно грубая: точный разбор RFC 5322 здесь не нужен,
# нужно отсечь пустое, пробелы и «имя без домена» до похода в Cloudflare.
_ADDRESS = re.compile(r"^[^@\s]+@[^@\s.]+(\.[^@\s.]+)+$")

_FIELDS = """id, to_address, from_address, subject, body_html, body_text, status,
             created_by, thread_id, work_item_id, approved_at, sent_at,
             cf_response, error, created_at, updated_at, version"""


class OutboxError(RuntimeError):
    """Отправка не состоялась по нашей причине: лимит, состояние, конфигурация."""


class DailyLimitReached(OutboxError):
    pass


def _row(r) -> dict:
    d = dict(r)
    for k in ("id", "thread_id", "work_item_id"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    if isinstance(d.get("cf_response"), str):
        d["cf_response"] = json.loads(d["cf_response"])
    d["message_id"] = _message_id(d.get("cf_response"))
    return d


def _cf_result(response) -> dict:
    if not isinstance(response, dict):
        return {}
    return response["result"] if isinstance(response.get("result"), dict) else response


def _message_id(response) -> str | None:
    value = _cf_result(response).get("message_id")
    return str(value) if value else None


def _check_address(value: str) -> str:
    value = (value or "").strip()
    if not _ADDRESS.match(value):
        raise ValueError(f"адрес получателя не похож на почтовый: «{value[:80]}»")
    return value


# ------------------------------------------------------------------- подпись

def signature() -> dict[str, str]:
    """Блок подписи из templates/mail/. Отдельным файлом, а не в теле письма:
    меняется в одном месте на все письма сразу, и его видно в git."""
    out = {}
    for key, name in (("html", "signature.html"), ("text", "signature.txt")):
        raw = (MAIL_TEMPLATES_DIR / name).read_text(encoding="utf-8")
        out[key] = raw.replace("{name}", MAIL_SIGNATURE_NAME).replace("{site}", MAIL_SITE_URL)
    return out


def _with_signature(body_html: str, body_text: str) -> tuple[str, str]:
    sig = signature()
    return (body_html.rstrip() + "\n" + sig["html"],
            body_text.rstrip() + "\n\n" + sig["text"])


def render(row: dict) -> dict:
    """Письмо ровно в том виде, в каком его соберёт путь отправки: From,
    Reply-To, Кому, Тема, текст и html с шаблонной подписью. Экран показывает
    это, а не свою версию, — чтобы «что вижу» и «что уйдёт» не расходились."""
    html, text = _with_signature(row["body_html"], row["body_text"])
    sig = signature()
    return {
        "from_name": MAIL_FROM_NAME, "from_address": MAIL_FROM_ADDRESS,
        "reply_to": MAIL_REPLY_TO, "to_address": row["to_address"],
        "subject": row["subject"], "text": text, "html": html,
        "signature_text": sig["text"], "signature_html": sig["html"],
        "message_id": _message_id(row.get("cf_response")),
    }


def _diff(prev: dict | None, cur: dict) -> str | None:
    """Что изменилось между версиями — unified diff строк текста плюс
    заголовки Кому/Тема, если менялись. Версии 1 сравнивать не с чем."""
    if prev is None:
        return None
    lines: list[str] = []
    if prev["to_address"] != cur["to_address"]:
        lines.append(f"Кому: {prev['to_address']} → {cur['to_address']}")
    if prev["subject"] != cur["subject"]:
        lines.append(f"Тема: {prev['subject']} → {cur['subject']}")
    body = list(difflib.unified_diff(
        prev["body_text"].splitlines(), cur["body_text"].splitlines(),
        fromfile=f"v{prev['version']}", tofile=f"v{cur['version']}", lineterm="", n=1,
    ))
    lines += body
    return "\n".join(lines) if lines else "без изменений"


async def _save_version(row: dict, edited_by: str) -> dict:
    """Новая версия черновика: снимок полей, md5 тела, diff к предыдущей."""
    prev = await db.fetchrow(
        """select version, to_address, subject, body_text from outbox_versions
            where outbox_id = $1::uuid order by version desc limit 1""",
        row["id"],
    )
    version = (prev["version"] if prev else 0) + 1
    cur = {"version": version, "to_address": row["to_address"], "subject": row["subject"],
           "body_text": row["body_text"]}
    diff = _diff(dict(prev) if prev else None, cur)
    v = await db.fetchrow(
        """insert into outbox_versions (outbox_id, version, to_address, subject, body_text,
                                        body_html, body_md5, edited_by, diff)
           values ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9)
           returning id, version, edited_by, diff, body_md5, created_at""",
        row["id"], version, row["to_address"], row["subject"], row["body_text"],
        row["body_html"], hashlib.md5(row["body_text"].encode("utf-8")).hexdigest(),
        edited_by, diff,
    )
    await db.execute("update outbox set version = $2 where id = $1::uuid", row["id"], version)
    return dict(v)


async def versions(outbox_id: str) -> list[dict]:
    rows = await db.fetch(
        """select id, version, to_address, subject, edited_by, diff, body_md5, created_at
             from outbox_versions where outbox_id = $1::uuid order by version desc""",
        outbox_id,
    )
    return [dict(r) for r in rows]


async def get(outbox_id: str) -> dict | None:
    """Письмо целиком: строка, рендер как при отправке, версии."""
    row = await db.fetchrow(f"select {_FIELDS} from outbox where id = $1::uuid", outbox_id)
    if row is None:
        return None
    d = _row(row)
    d["render"] = render(d)
    d["versions"] = await versions(outbox_id)
    return d


# -------------------------------------------------------------- предохранитель

async def daily_usage() -> dict:
    """Сколько писем уже ушло сегодня (сутки — в часовом поясе TZ, как весь календарь).

    В счёт идут и строки в состоянии approved: это письма, уже отданные на
    отправку. Иначе десяток одновременных одобрений проскочил бы мимо потолка.
    """
    row = await db.fetchrow(
        """select count(*) filter (
                     where status = 'sent'
                       and (sent_at at time zone $1)::date
                         = (now() at time zone $1)::date
                 )::int as sent_today,
                  count(*) filter (where status = 'approved')::int as in_flight
             from outbox""", TIMEZONE
    )
    used = int(row["sent_today"]) + int(row["in_flight"])
    return {"limit": MAIL_DAILY_LIMIT, "sent_today": int(row["sent_today"]),
            "in_flight": int(row["in_flight"]), "used": used,
            "left": max(0, MAIL_DAILY_LIMIT - used)}


async def _warn_limit(usage: dict, to_address: str) -> None:
    """Уведомление о потолке — не чаще одного за сутки: смысл предохранителя в
    том, чтобы остановить цикл, а не в том, чтобы залить Telegram сотней строк."""
    already = await db.fetchrow(
        """select 1 from notifications
            where source = 'outbox' and kind = 'limit'
              and (created_at at time zone $1)::date
                = (now() at time zone $1)::date
            limit 1""", TIMEZONE
    )
    if already:
        return
    await notify.create(
        "outbox", "limit", "Почта: дневной лимит отправки исчерпан",
        f"Потолок {usage['limit']} писем в сутки. Сегодня ушло {usage['sent_today']}, "
        f"в отправке {usage['in_flight']}. Письмо для {to_address} осталось черновиком.",
    )


# --------------------------------------------------------------- черновики

async def create_draft(*, to_address: str, subject: str, body_html: str, body_text: str,
                       created_by: str, thread_id: str | None = None,
                       work_item_id: str | None = None) -> dict:
    to_address = _check_address(to_address)
    subject = (subject or "").strip()
    if not subject:
        raise ValueError("тема письма обязательна")
    if not (body_html or "").strip() or not (body_text or "").strip():
        raise ValueError("нужны обе версии тела: html и text — часть клиентов "
                         "показывает только текстовую")
    _check_size(subject, *_with_signature(body_html, body_text))
    if thread_id is not None:
        exists = await db.fetchrow("select id from inbox where id = $1::uuid", thread_id)
        if exists is None:
            raise ValueError("thread_id: такого письма во входящих нет")
    if work_item_id is not None:
        exists = await db.fetchrow("select id from work_items where id = $1::uuid", work_item_id)
        if exists is None:
            raise ValueError("work_item_id: такой карточки работы нет")

    row = await db.fetchrow(
        f"""insert into outbox (to_address, from_address, subject, body_html, body_text,
                                created_by, thread_id, work_item_id)
            values ($1, $2, $3, $4, $5, $6, $7::uuid, $8::uuid)
            returning {_FIELDS}""",
        to_address, MAIL_FROM_ADDRESS, subject, body_html, body_text,
        created_by, thread_id, work_item_id,
    )
    log.info("исходящая: черновик %s для %s завёл %s", row["id"], to_address, created_by)
    d = _row(row)
    await _save_version(d, created_by)
    return d


def _check_size(subject: str, body_html: str, body_text: str) -> None:
    size = len(subject.encode()) + len(body_html.encode()) + len(body_text.encode())
    if size > MAIL_MAX_MESSAGE_BYTES:
        raise ValueError(f"письмо {size} байт — потолок Cloudflare "
                         f"{MAIL_MAX_MESSAGE_BYTES} байт вместе с вложениями")


async def edit_draft(outbox_id: str, *, to_address: str | None = None,
                     subject: str | None = None, body_html: str | None = None,
                     body_text: str | None = None, edited_by: str = "max") -> dict | None:
    """Правка текста перед отправкой. Только пока письмо черновик: менять то,
    что уже одобрено или ушло, значит расходиться с тем, что увидел получатель.
    Каждое сохранение — новая версия (outbox_versions): кто, когда, diff строк."""
    current = await db.fetchrow(f"select {_FIELDS} from outbox where id = $1::uuid", outbox_id)
    if current is None:
        return None
    if current["status"] != "draft":
        raise OutboxError(f"править можно только черновик, а письмо в состоянии "
                          f"«{current['status']}»")
    if to_address is not None:
        to_address = _check_address(to_address)
    if subject is not None and not subject.strip():
        raise ValueError("тема письма обязательна")
    for name, value in (("body_html", body_html), ("body_text", body_text)):
        if value is not None and not value.strip():
            raise ValueError(f"{name}: пустое тело не отправляется")
    _check_size(
        (subject if subject is not None else current["subject"]),
        *_with_signature(body_html if body_html is not None else current["body_html"],
                         body_text if body_text is not None else current["body_text"]),
    )
    row = await db.fetchrow(
        f"""update outbox
               set to_address = coalesce($2, to_address),
                   subject    = coalesce($3, subject),
                   body_html  = coalesce($4, body_html),
                   body_text  = coalesce($5, body_text),
                   updated_at = now()
             where id = $1::uuid and status = 'draft'
            returning {_FIELDS}""",
        outbox_id, to_address, subject.strip() if subject else None, body_html, body_text,
    )
    if row is None:
        return None
    d = _row(row)
    v = await _save_version(d, edited_by)
    d["version"] = v["version"]
    return d


async def cancel(outbox_id: str) -> dict | None:
    """Отмена. Отправленное не отменяется — это уже у получателя."""
    current = await db.fetchrow("select status from outbox where id = $1::uuid", outbox_id)
    if current is None:
        return None
    if current["status"] in ("sent", "canceled"):
        raise OutboxError(f"письмо в состоянии «{current['status']}» не отменяется")
    row = await db.fetchrow(
        f"""update outbox set status = 'canceled', updated_at = now()
             where id = $1::uuid and status in ('draft', 'approved', 'failed')
            returning {_FIELDS}""",
        outbox_id,
    )
    return _row(row) if row else None


# ------------------------------------------------ единственный путь наружу

async def approve_and_send(outbox_id: str, approved_by: str) -> dict:
    """Переход approved → sent. Единственное место, откуда письмо уходит наружу.

    Одобрение забирает строку одним условным UPDATE: два одновременных нажатия
    «отправить» дадут одну отправку, второе увидит, что черновика больше нет.
    """
    claimed = await db.fetchrow(
        f"""update outbox set status = 'approved', approved_at = now(),
                              error = null, updated_at = now()
             where id = $1::uuid and status in ('draft', 'failed')
            returning {_FIELDS}""",
        outbox_id,
    )
    if claimed is None:
        current = await db.fetchrow("select status from outbox where id = $1::uuid", outbox_id)
        if current is None:
            raise LookupError("письма с таким id нет")
        raise OutboxError(f"одобрять можно черновик или неудачную отправку, "
                          f"а письмо в состоянии «{current['status']}»")

    usage = await daily_usage()
    if usage["used"] > usage["limit"]:
        await db.execute(
            "update outbox set status = 'draft', approved_at = null, updated_at = now() "
            "where id = $1::uuid", outbox_id,
        )
        await _warn_limit(usage, claimed["to_address"])
        log.warning("исходящая: отказ по дневному лимиту (%s из %s), письмо %s "
                    "осталось черновиком", usage["used"] - 1, usage["limit"], outbox_id)
        raise DailyLimitReached(
            f"дневной лимит {usage['limit']} писем исчерпан: сегодня ушло "
            f"{usage['sent_today']}. Письмо осталось черновиком."
        )

    log.info("исходящая: %s одобрил письмо %s для %s", approved_by, outbox_id,
             claimed["to_address"])
    html, text = _with_signature(claimed["body_html"], claimed["body_text"])
    try:
        response = await _send_via_cloudflare(
            to_address=claimed["to_address"], subject=claimed["subject"],
            body_html=html, body_text=text,
        )
    except OutboxError as exc:
        row = await db.fetchrow(
            f"""update outbox set status = 'failed', error = $2, updated_at = now()
                 where id = $1::uuid returning {_FIELDS}""",
            outbox_id, str(exc)[:1000],
        )
        log.error("исходящая: письмо %s не ушло — %s", outbox_id, exc)
        return _row(row)

    bounced = _permanent_bounces(response)
    row = await db.fetchrow(
        f"""update outbox set status = 'sent', sent_at = now(), cf_response = $2::jsonb,
                              error = $3, updated_at = now()
             where id = $1::uuid returning {_FIELDS}""",
        outbox_id, json.dumps(response, ensure_ascii=False),
        ("Cloudflare вернул permanent_bounce: адрес не принимает почту"
         if bounced else None),
    )
    log.info("исходящая: письмо %s ушло на %s%s", outbox_id, claimed["to_address"],
             " (permanent_bounce)" if bounced else "")
    return _row(row)


def _permanent_bounces(response: dict[str, Any]) -> list:
    body = response.get("result") if isinstance(response.get("result"), dict) else response
    value = body.get("permanent_bounces") if isinstance(body, dict) else None
    return value if isinstance(value, list) else []


async def _send_via_cloudflare(*, to_address: str, subject: str,
                               body_html: str, body_text: str) -> dict:
    """Сам вызов Cloudflare. Приватная намеренно: наружу письмо выпускает
    только approve_and_send, и другого вызывающего у этой функции быть не должно."""
    try:
        token = secret("cloudflare_email_token")
    except SecretMissing as exc:
        raise OutboxError("секрет cloudflare_email_token недоступен — отправка закрыта") from exc

    payload = {
        "to": to_address,
        # REST-вариант: address, не email. И reply_to, не replyTo.
        "from": {"address": MAIL_FROM_ADDRESS, "name": MAIL_FROM_NAME},
        "reply_to": MAIL_REPLY_TO,
        "subject": subject,
        "html": body_html,
        "text": body_text,
    }
    try:
        async with httpx.AsyncClient(timeout=MAIL_SEND_TIMEOUT_S) as client:
            resp = await client.post(
                CF_EMAIL_SEND_URL, json=payload,
                headers={"Authorization": f"Bearer {token}",
                         "Content-Type": "application/json"},
            )
    except httpx.HTTPError as exc:
        raise OutboxError(f"сеть: {type(exc).__name__}") from exc

    try:
        body = resp.json()
    except ValueError:
        # Токен только в заголовке, эхо запроса его не содержит.
        raise OutboxError(f"{resp.status_code}: ответ не разобрать — {resp.text[:300]}") from None
    if resp.status_code != 200 or body.get("success") is False:
        errors = body.get("errors") or body
        raise OutboxError(f"{resp.status_code}: {json.dumps(errors, ensure_ascii=False)[:500]}")
    return body


# ------------------------------------------------------------------- чтение

async def listing(status: str | None = None, limit: int = 100) -> list[dict]:
    if status is not None and status not in STATUSES:
        raise ValueError(f"статус письма — одно из {', '.join(STATUSES)}")
    rows = await db.fetch(
        f"""select {_FIELDS} from outbox
             where ($1::text is null or status = $1)
             order by created_at desc limit $2""",
        status, limit,
    )
    return [_row(r) for r in rows]


async def counts() -> dict[str, int]:
    rows = await db.fetch("select status, count(*) as n from outbox group by status")
    out = {s: 0 for s in STATUSES}
    for r in rows:
        out[r["status"]] = int(r["n"])
    return out


async def bounce_rate() -> dict:
    """Доля отказов за 7 дней — тот же показатель, что в панели Cloudflare."""
    row = await db.fetchrow("select * from outbox_bounce_rate_7d")
    d = dict(row) if row else {}
    if d.get("bounce_rate_pct") is not None:
        d["bounce_rate_pct"] = float(d["bounce_rate_pct"])
    return d
