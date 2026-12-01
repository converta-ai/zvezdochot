"""Память агентов — knowledge_base (docs/architecture.md, пункт A постановки 27.08.2026).

Пишут и читают агенты только через приложение: перед ответом агента сюда
приходит вопрос владельца (recall → блок ПАМЯТЬ в промт), после ответа —
эпизод обмена (remember). Эмбеддинги — алиас `embed` (voyage-4-large, 1024),
реранк — алиас `rerank`; оба через LiteLLM под ключом Оркестратора.

Память не имеет права ронять чат: любая ошибка здесь логируется и превращается
в «памяти нет», а не в 500 на сообщение.
"""
from __future__ import annotations

import hashlib
import logging

import httpx

from . import db
from .config import LITELLM_URL, secret

log = logging.getLogger("orchestrator.memory")

EMBED_MODEL = "voyage-4-large"
DIMS = 1024
EPISODE_TTL_DAYS = 180        # эпизоды протухают через полгода, decision — никогда
_VEC_TOP = 20                 # кандидатов из векторного поиска
_TSV_TOP = 20                 # кандидатов из полнотекстового
_RRF_K = 60


def _hash(body: str) -> str:
    return hashlib.sha256(" ".join(body.split()).lower().encode("utf-8")).hexdigest()


async def _embed(text: str) -> str | None:
    """Вектор текста строкой '[…]' для приведения к halfvec на стороне базы."""
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{LITELLM_URL}/v1/embeddings",
                headers={"Authorization": f"Bearer {secret('vkey_orchestrator')}"},
                # dimensions обязателен: без него voyage-4-large отдаёт 3072,
                # а колонка и индекс — halfvec(1024) (docs/architecture.md).
                json={"model": "embed", "input": [text[:8000]], "dimensions": DIMS},
            )
        resp.raise_for_status()
        vec = resp.json()["data"][0]["embedding"]
        if len(vec) != DIMS:
            log.warning("эмбеддинг пришёл с %d измерениями вместо %d", len(vec), DIMS)
            return None
        return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
    except Exception as exc:
        log.warning("эмбеддинг не получен: %s", f"{type(exc).__name__}: {exc}"[:200])
        return None


async def _rerank(query: str, docs: list[str]) -> list[int] | None:
    """Порядок индексов документов по релевантности; None — реранк недоступен."""
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                f"{LITELLM_URL}/rerank",
                headers={"Authorization": f"Bearer {secret('vkey_orchestrator')}"},
                json={"model": "rerank", "query": query[:2000], "documents": docs},
            )
        resp.raise_for_status()
        results = resp.json().get("results") or []
        order = [r["index"] for r in
                 sorted(results, key=lambda r: r.get("relevance_score", 0), reverse=True)]
        return order or None
    except Exception as exc:
        log.warning("реранк недоступен: %s", f"{type(exc).__name__}: {exc}"[:200])
        return None


async def remember(agent: str, body: str, *, memory_type: str = "episodic",
                   chat_id: str | None = None, project_id: str | None = None,
                   data_class: str = "internal") -> bool:
    """Одна запись памяти. Дубликат (тот же агент и текст) молча пропускается."""
    body = body.strip()
    if not body:
        return False
    try:
        vec = await _embed(body)
        row = await db.fetchrow(
            """insert into knowledge_base
                 (agent, memory_type, body, chunk_hash, embedding, embedding_model,
                  dims, embedded_at, data_class, chat_id, project_id, expires_at)
               values ($1, $2, $3, $4, $5::halfvec(1024), $6, $7,
                       case when $5::text is null then null else now() end,
                       $8, $9, $10,
                       case when $2 = 'episodic'
                            then now() + make_interval(days => $11) end)
               on conflict (agent, chunk_hash) do nothing
               returning id""",
            agent, memory_type, body[:6000], _hash(body), vec, EMBED_MODEL,
            DIMS, data_class, chat_id, project_id, EPISODE_TTL_DAYS,
        )
        return row is not None
    except Exception as exc:
        log.warning("память: запись не удалась: %s", f"{type(exc).__name__}: {exc}"[:200])
        return False


async def recall(query: str, *, agent: str | None = None, limit: int = 5) -> list[dict]:
    """Гибридный поиск: вектор + tsvector, слияние RRF, реранк топа."""
    query = query.strip()
    if not query:
        return []
    try:
        ranked: dict[int, float] = {}
        rows_by_id: dict[int, dict] = {}

        vec = await _embed(query)
        if vec is not None:
            vrows = await db.fetch(
                """select id, agent, memory_type, body, created_at
                   from knowledge_base
                   where embedding is not null
                     and (expires_at is null or expires_at > now())
                     and ($2::text is null or agent = $2)
                   order by embedding <=> $1::halfvec(1024)
                   limit $3""",
                vec, agent, _VEC_TOP,
            )
            for i, r in enumerate(vrows):
                ranked[r["id"]] = ranked.get(r["id"], 0) + 1 / (_RRF_K + i + 1)
                rows_by_id[r["id"]] = dict(r)

        trows = await db.fetch(
            """select id, agent, memory_type, body, created_at,
                      ts_rank(tsv, q) as rank
               from knowledge_base,
                    plainto_tsquery('russian', $1) q
               where tsv @@ q
                 and (expires_at is null or expires_at > now())
                 and ($2::text is null or agent = $2)
               order by rank desc
               limit $3""",
            query, agent, _TSV_TOP,
        )
        for i, r in enumerate(trows):
            ranked[r["id"]] = ranked.get(r["id"], 0) + 1 / (_RRF_K + i + 1)
            rows_by_id.setdefault(r["id"], {k: r[k] for k in
                                            ("id", "agent", "memory_type", "body", "created_at")})

        if not ranked:
            return []
        merged = sorted(ranked, key=ranked.get, reverse=True)[:max(limit * 3, limit)]
        docs = [rows_by_id[i]["body"] for i in merged]
        order = await _rerank(query, docs)
        picked = ([merged[i] for i in order] if order else merged)[:limit]

        await db.execute(
            """update knowledge_base
               set last_accessed_at = now(), access_count = access_count + 1
               where id = any($1::bigint[])""",
            picked,
        )
        return [rows_by_id[i] for i in picked]
    except Exception as exc:
        log.warning("память: поиск не удался: %s", f"{type(exc).__name__}: {exc}"[:200])
        return []


async def block(query: str, *, agent: str | None = None) -> str:
    """Блок ПАМЯТЬ для промта. Пусто — если вспомнить нечего."""
    items = await recall(query, agent=agent)
    if not items:
        return ""
    lines = ["ПАМЯТЬ (записи базы знаний, найденные по этому сообщению):"]
    for it in items:
        when = it["created_at"].strftime("%Y-%m-%d") if it.get("created_at") else ""
        lines.append(f"  - [{it['agent']}, {it['memory_type']}, {when}] "
                     + " ".join(str(it["body"]).split())[:500])
    lines.append("КОНЕЦ ПАМЯТИ.")
    return "\n".join(lines)
