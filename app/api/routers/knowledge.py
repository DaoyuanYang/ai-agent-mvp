"""Knowledge base endpoints: search, documents, stats, reindex."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_customer_scope, require_roles
from app.db.models.agent import Chunk, Document, User
from app.db.session import get_db
from app.rag.embedder import Embedder, EmbeddingError
from app.rag.indexer import embed_pending_chunks
from app.rag.retriever import hybrid_search
from app.services.masking import build_masker

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


def _visible(stmt, scope: set[uuid.UUID] | None):
    if scope is None:
        return stmt
    return stmt.where(
        or_(
            Document.visibility.in_(("team", "public")),
            Document.customer_id.in_(scope),
        )
    )


@router.get("/search")
async def search(
    q: str = Query(min_length=1, max_length=300),
    limit: int = Query(8, ge=1, le=20),
    customer: str | None = Query(None),
    doc_type: str | None = Query(None),
    scope: set[uuid.UUID] | None = Depends(get_customer_scope),
    db: AsyncSession = Depends(get_db),
) -> dict:
    masker = await build_masker(db, scope)
    resolved_query = masker.unmask_text(q) or q
    resolved_customer = (masker.resolve(customer) or customer) if customer else None
    hits = await hybrid_search(db, resolved_query, scope=scope, limit=limit, use_rerank=True)
    if resolved_customer:
        hits = [hit for hit in hits if hit.customer == resolved_customer]
    if doc_type:
        hits = [hit for hit in hits if hit.doc_type == doc_type]
    return masker.mask_value(
        {
            "query": q,
            "count": len(hits),
            "results": [
                {
                    **hit.citation(),
                    "score": hit.score,
                    "routes": hit.routes,
                    "snippet": hit.content[:600],
                }
                for hit in hits
            ],
        }
    )


@router.get("/documents")
async def documents(
    search: str | None = Query(None, max_length=200),
    doc_type: str | None = Query(None),
    status_filter: str = Query("active", alias="status"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    scope: set[uuid.UUID] | None = Depends(get_customer_scope),
    db: AsyncSession = Depends(get_db),
) -> dict:
    masker = await build_masker(db, scope)
    counts = (
        select(Chunk.document_id, func.count().label("chunk_count"))
        .group_by(Chunk.document_id)
        .subquery()
    )
    stmt = (
        select(Document, func.coalesce(counts.c.chunk_count, 0))
        .outerjoin(counts, counts.c.document_id == Document.id)
        .where(Document.status == status_filter)
    )
    stmt = _visible(stmt, scope)
    if doc_type:
        stmt = stmt.where(Document.doc_type == doc_type)
    if search:
        pattern = f"%{masker.unmask_exact(search.strip())}%"
        stmt = stmt.where(
            or_(
                Document.title.ilike(pattern),
                Document.customer_name_raw.ilike(pattern),
                Document.source_key.ilike(pattern),
            )
        )
    total = (
        await db.execute(select(func.count()).select_from(stmt.subquery()))
    ).scalar_one()
    rows = (
        await db.execute(
            stmt.order_by(Document.updated_at.desc().nulls_last(), Document.title)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return masker.mask_value(
        {
            "total": int(total),
            "items": [
                {
                    "id": str(document.id),
                    "title": document.title,
                    "docType": document.doc_type,
                    "customer": document.customer_name_raw,
                    "visibility": document.visibility,
                    "sourceKey": document.source_key,
                    "url": document.url,
                    "status": document.status,
                    "chunkCount": int(chunk_count),
                    "indexedAt": document.indexed_at.isoformat() if document.indexed_at else None,
                    "updatedAt": document.updated_at.isoformat() if document.updated_at else None,
                }
                for document, chunk_count in rows
            ],
        }
    )


@router.get("/stats")
async def stats(
    scope: set[uuid.UUID] | None = Depends(get_customer_scope),
    db: AsyncSession = Depends(get_db),
) -> dict:
    docs_stmt = select(func.count()).select_from(Document).where(Document.status == "active")
    docs_stmt = _visible(docs_stmt, scope)
    docs_total = int((await db.execute(docs_stmt)).scalar_one())

    chunk_stmt = (
        select(func.count())
        .select_from(Chunk)
        .join(Document, Document.id == Chunk.document_id)
        .where(Document.status == "active")
    )
    if scope is not None:
        chunk_stmt = chunk_stmt.where(
            or_(
                Document.visibility.in_(("team", "public")),
                Document.customer_id.in_(scope),
            )
        )
    chunks_total = int((await db.execute(chunk_stmt)).scalar_one())
    embedded = int(
        (
            await db.execute(
                chunk_stmt.where(Chunk.embedding.is_not(None))
            )
        ).scalar_one()
    )

    by_type = (
        await db.execute(
            _visible(
                select(Document.doc_type, func.count())
                .where(Document.status == "active")
                .group_by(Document.doc_type),
                scope,
            )
        )
    ).all()
    last_indexed = (
        await db.execute(select(func.max(Document.indexed_at)).where(Document.status == "active"))
    ).scalar_one()

    return {
        "documents": docs_total,
        "chunks": chunks_total,
        "embeddedChunks": embedded,
        "byType": {row[0]: int(row[1]) for row in by_type},
        "lastIndexedAt": last_indexed.isoformat() if last_indexed else None,
    }


@router.post("/reindex")
async def reindex(
    limit: int = Query(200, ge=1, le=2000),
    _: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        processed = await embed_pending_chunks(db, Embedder(), limit=limit)
    except EmbeddingError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"embedding unavailable: {exc}"
        ) from exc
    return {"embedded": processed}


@router.delete("/documents/{document_id}")
async def delete_document(
    document_id: uuid.UUID,
    _: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    document = await db.get(Document, document_id)
    if document is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document_not_found")
    await db.delete(document)
    await db.commit()
    return {"ok": True}
