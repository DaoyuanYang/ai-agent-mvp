"""Hybrid retrieval: pgvector + tsvector keyword + trigram/ILIKE, fused with RRF."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import httpx
import structlog
from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models.agent import Chunk, Document
from app.rag.embedder import Embedder, EmbeddingError
from app.rag.text import tokenize

log = structlog.get_logger(__name__)

RRF_K = 60
CANDIDATES = 30
DEFAULT_LIMIT = 8


@dataclass
class Hit:
    chunk_id: int
    document_id: uuid.UUID
    title: str
    section: str | None
    customer: str | None
    source_key: str
    doc_type: str
    visibility: str
    url: str | None
    content: str
    score: float
    routes: list[str]

    def citation(self) -> dict:
        return {
            "documentId": str(self.document_id),
            "chunkId": self.chunk_id,
            "title": self.title,
            "section": self.section,
            "customer": self.customer,
            "sourceKey": self.source_key,
            "docType": self.doc_type,
            "url": self.url,
        }


def _visible(stmt: Select, scope: set[uuid.UUID] | None) -> Select:
    if scope is None:
        return stmt
    return stmt.where(
        or_(
            Document.visibility.in_(("team", "public")),
            Document.customer_id.in_(scope),
        )
    )


def _base_select() -> Select:
    return (
        select(
            Chunk.id,
            Chunk.document_id,
            Chunk.content,
            Chunk.section_path,
            Document.title,
            Document.customer_name_raw,
            Document.source_key,
            Document.doc_type,
            Document.visibility,
            Document.url,
            Document.customer_id,
        )
        .join(Document, Document.id == Chunk.document_id)
        .where(Document.status == "active")
    )


def _hit(row, score: float, routes: list[str]) -> Hit:
    return Hit(
        chunk_id=row.id,
        document_id=row.document_id,
        title=row.title,
        section=row.section_path,
        customer=row.customer_name_raw,
        source_key=row.source_key,
        doc_type=row.doc_type,
        visibility=row.visibility,
        url=row.url,
        content=row.content,
        score=score,
        routes=routes,
    )


async def _vector_rows(
    db: AsyncSession, query_vector: list[float], scope: set[uuid.UUID] | None, limit: int
) -> list:
    distance = Chunk.embedding.cosine_distance(query_vector)
    stmt = (
        _visible(_base_select(), scope)
        .where(Chunk.embedding.is_not(None))
        .order_by(distance)
        .limit(limit)
    )
    return (await db.execute(stmt)).all()


async def _keyword_rows(
    db: AsyncSession, query: str, scope: set[uuid.UUID] | None, limit: int
) -> list:
    tokens = tokenize(query)
    if not tokens:
        return []
    ts_query = func.to_tsquery("simple", " | ".join(tokens[:40]))
    rank = func.ts_rank_cd(Chunk.ts_tokens, ts_query)
    stmt = (
        _visible(_base_select(), scope)
        .where(Chunk.ts_tokens.op("@@")(ts_query))
        .order_by(rank.desc())
        .limit(limit)
    )
    return (await db.execute(stmt)).all()


async def _trigram_rows(
    db: AsyncSession, query: str, scope: set[uuid.UUID] | None, limit: int
) -> list:
    phrase = query.strip()
    if len(phrase) < 2:
        return []
    stmt = (
        _visible(_base_select(), scope)
        .where(Chunk.content.ilike(f"%{phrase}%"))
        .order_by(func.word_similarity(phrase, Chunk.content).desc())
        .limit(limit)
    )
    try:
        return (await db.execute(stmt)).all()
    except Exception as exc:  # noqa: BLE001 - trigram route is best-effort
        log.warning("trigram_route_failed", error=str(exc))
        return []


def rrf_fuse(ranked_lists: list[tuple[str, list]], limit: int) -> list[Hit]:
    scores: dict[int, float] = {}
    routes: dict[int, list[str]] = {}
    rows: dict[int, object] = {}
    for route, rows_list in ranked_lists:
        for rank, row in enumerate(rows_list):
            scores[row.id] = scores.get(row.id, 0.0) + 1.0 / (RRF_K + rank + 1)
            routes.setdefault(row.id, []).append(route)
            rows.setdefault(row.id, row)
    ordered = sorted(scores, key=lambda chunk_id: scores[chunk_id], reverse=True)[:limit]
    return [_hit(rows[chunk_id], round(scores[chunk_id], 6), routes[chunk_id]) for chunk_id in ordered]


async def _rerank(query: str, hits: list[Hit], limit: int) -> list[Hit]:
    settings = get_settings()
    if not settings.rerank_base_url or not hits:
        return hits[:limit]
    url = settings.rerank_base_url.rstrip("/")
    if not url.endswith("/rerank"):
        url = f"{url}/rerank"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                url,
                json={
                    "model": settings.rerank_model,
                    "query": query,
                    "documents": [hit.content[:4000] for hit in hits],
                    "top_n": limit,
                },
            )
            response.raise_for_status()
            results = response.json().get("results") or []
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("rerank_failed", error=str(exc))
        return hits[:limit]

    reranked: list[Hit] = []
    for item in results[:limit]:
        index = item.get("index")
        if not isinstance(index, int) or not 0 <= index < len(hits):
            continue
        hit = hits[index]
        hit.score = float(item.get("relevance_score") or item.get("score") or hit.score)
        hit.routes.append("rerank")
        reranked.append(hit)
    return reranked or hits[:limit]


async def hybrid_search(
    db: AsyncSession,
    query: str,
    *,
    scope: set[uuid.UUID] | None,
    limit: int = DEFAULT_LIMIT,
    candidates: int = CANDIDATES,
    embedder: Embedder | None = None,
    use_rerank: bool = True,
) -> list[Hit]:
    query = query.strip()
    if not query:
        return []

    ranked: list[tuple[str, list]] = []
    embedder = embedder or Embedder()
    try:
        vector = await embedder.embed_one(query)
    except EmbeddingError as exc:
        log.warning("query_embedding_failed", error=str(exc))
        vector = None
    if vector is not None:
        ranked.append(("vector", await _vector_rows(db, vector, scope, candidates)))
    ranked.append(("keyword", await _keyword_rows(db, query, scope, candidates)))
    ranked.append(("trigram", await _trigram_rows(db, query, scope, candidates)))

    fused = rrf_fuse(ranked, candidates)
    if use_rerank:
        return await _rerank(query, fused, limit)
    return fused[:limit]
