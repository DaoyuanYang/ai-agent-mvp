"""Indexing pipeline: chunk -> tokenize -> embed -> upsert documents/chunks."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.masking import get_global_masker
from app.db.models.agent import Chunk, Document
from app.db.models.biz import Customer
from app.rag.chunker import Chunk as ParsedChunk
from app.rag.chunker import chunk_markdown
from app.rag.embedder import Embedder, EmbeddingError
from app.rag.loader import LoadedDocument
from app.rag.text import normalize_customer_name, token_text
from app.services.masking import refresh_global_masker

log = structlog.get_logger(__name__)


@dataclass
class IndexStats:
    docs_seen: int = 0
    docs_indexed: int = 0
    docs_skipped: int = 0
    docs_failed: int = 0
    chunks_written: int = 0
    embedded: int = 0
    embedding_failed_docs: int = 0
    archived: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "docsSeen": self.docs_seen,
            "docsIndexed": self.docs_indexed,
            "docsSkipped": self.docs_skipped,
            "docsFailed": self.docs_failed,
            "chunksWritten": self.chunks_written,
            "embedded": self.embedded,
            "embeddingFailedDocs": self.embedding_failed_docs,
            "archived": self.archived,
        }


class CustomerIndex:
    def __init__(self) -> None:
        self.by_name: dict[str, uuid.UUID] = {}
        self.by_normalized: dict[str, uuid.UUID] = {}

    def add(self, customer_id: uuid.UUID, name: str, aliases: list[str]) -> None:
        self.by_name.setdefault(name, customer_id)
        self.by_normalized.setdefault(normalize_customer_name(name), customer_id)
        for alias in aliases or []:
            alias = alias.strip()
            if alias:
                self.by_name.setdefault(alias, customer_id)
                self.by_normalized.setdefault(normalize_customer_name(alias), customer_id)

    def lookup(self, raw: str) -> uuid.UUID | None:
        raw = raw.strip()
        if not raw:
            return None
        if raw in self.by_name:
            return self.by_name[raw]
        return self.by_normalized.get(normalize_customer_name(raw))


async def load_customer_index(db: AsyncSession) -> CustomerIndex:
    index = CustomerIndex()
    rows = (await db.execute(select(Customer.id, Customer.customer_name, Customer.aliases))).all()
    for row in rows:
        if row.customer_name:
            index.add(row.id, row.customer_name, list(row.aliases or []))
    return index


async def resolve_customer(
    db: AsyncSession, raw: str | None, index: CustomerIndex
) -> uuid.UUID | None:
    if not raw:
        return None
    found = index.lookup(raw)
    if found:
        return found
    score = func.similarity(Customer.customer_name, raw)
    row = (
        await db.execute(
            select(Customer.id)
            .where(Customer.customer_name.is_not(None), score > 0.35)
            .order_by(score.desc())
            .limit(1)
        )
    ).first()
    return row[0] if row else None


def _embedding_text(doc: LoadedDocument, chunk: ParsedChunk) -> str:
    header = " · ".join(
        part
        for part in (doc.customer_name_raw, doc.title, chunk.section_path)
        if part
    )
    return f"{header}\n{chunk.text}" if header else chunk.text


def _token_text(doc: LoadedDocument, chunk: ParsedChunk) -> str:
    header = " ".join(
        part
        for part in (doc.customer_name_raw, doc.title, chunk.section_path)
        if part
    )
    return token_text(f"{header}\n{chunk.text}")


async def _chunk_count(db: AsyncSession, document_id: uuid.UUID) -> int:
    return int(
        (
            await db.execute(
                select(func.count()).select_from(Chunk).where(Chunk.document_id == document_id)
            )
        ).scalar_one()
    )


async def index_document(
    db: AsyncSession,
    doc: LoadedDocument,
    *,
    customer_index: CustomerIndex,
    embedder: Embedder | None,
) -> tuple[str, int, int]:
    """Index one document. Returns (status, chunks_written, embedded_count)."""
    existing = (
        await db.execute(
            select(Document).where(
                Document.source_type == doc.source_type,
                Document.source_key == doc.source_key,
            )
        )
    ).scalar_one_or_none()

    customer_id = await resolve_customer(db, doc.customer_name_raw, customer_index)
    now = datetime.now(UTC)

    if existing is not None:
        if (
            existing.status == "active"
            and existing.content_hash == doc.content_hash
            and (not existing.indexed_at or await _chunk_count(db, existing.id) > 0)
        ):
            return "skipped", 0, 0
        document = existing
        document.title = doc.title
        document.doc_type = doc.doc_type
        document.customer_id = customer_id
        document.customer_name_raw = doc.customer_name_raw
        document.visibility = doc.visibility
        document.content_hash = doc.content_hash
        document.status = "active"
        document.doc_metadata = doc.doc_metadata
    else:
        document = Document(
            source_type=doc.source_type,
            source_key=doc.source_key,
            title=doc.title,
            doc_type=doc.doc_type,
            customer_id=customer_id,
            customer_name_raw=doc.customer_name_raw,
            visibility=doc.visibility,
            content_hash=doc.content_hash,
            status="active",
            doc_metadata=doc.doc_metadata,
        )
        db.add(document)

    await db.flush()
    await db.execute(delete(Chunk).where(Chunk.document_id == document.id))

    parsed = chunk_markdown(doc.content)
    vectors: list[list[float] | None] = [None] * len(parsed)
    embedding_failed = False
    if embedder is not None and parsed:
        try:
            vectors = await embedder.embed([_embedding_text(doc, chunk) for chunk in parsed])
        except EmbeddingError as exc:
            embedding_failed = True
            log.warning(
                "document_embedding_failed",
                source_key=doc.source_key,
                error=str(exc),
            )

    embedded = 0
    for chunk, vector in zip(parsed, vectors, strict=True):
        db.add(
            Chunk(
                document_id=document.id,
                seq=chunk.seq,
                content=chunk.text,
                content_tokens=_token_text(doc, chunk),
                token_count=chunk.token_count,
                section_path=chunk.section_path,
                embedding=vector,
                chunk_metadata={"source_key": doc.source_key},
            )
        )
        if vector is not None:
            embedded += 1

    document.indexed_at = now
    document.updated_at = now
    await db.flush()
    return ("embedded_partial" if embedding_failed else "indexed"), len(parsed), embedded


async def index_local_documents(
    db: AsyncSession,
    docs: list[LoadedDocument],
    *,
    embedder: Embedder | None,
    prune: bool = True,
) -> IndexStats:
    stats = IndexStats(docs_seen=len(docs))
    await refresh_global_masker(db)
    customer_index = await load_customer_index(db)
    seen_keys: set[str] = set()

    for doc in docs:
        seen_keys.add(doc.source_key)
        try:
            async with db.begin_nested():
                status, chunks, embedded = await index_document(
                    db, doc, customer_index=customer_index, embedder=embedder
                )
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop a batch
            stats.docs_failed += 1
            detail = f"{doc.source_key}: {exc}"
            global_masker = get_global_masker()
            stats.errors.append(
                (global_masker.mask_text(detail) or detail) if global_masker else detail
            )
            log.warning("document_index_failed", source_key=doc.source_key, error=str(exc))
            continue

        if status == "skipped":
            stats.docs_skipped += 1
        else:
            stats.docs_indexed += 1
            stats.chunks_written += chunks
            stats.embedded += embedded
            if status == "embedded_partial":
                stats.embedding_failed_docs += 1

    if prune and seen_keys:
        result = await db.execute(
            select(Document.id).where(
                Document.source_type == "local_md",
                Document.status == "active",
                Document.source_key.not_in(seen_keys),
            )
        )
        stale = result.scalars().all()
        for document_id in stale:
            document = await db.get(Document, document_id)
            if document:
                document.status = "archived"
                document.updated_at = datetime.now(UTC)
        stats.archived = len(stale)

    await db.commit()
    return stats


async def embed_pending_chunks(
    db: AsyncSession, embedder: Embedder, *, limit: int = 500
) -> int:
    """Embed chunks that were stored without a vector (e.g. embedding was down)."""
    rows = (
        await db.execute(
            select(Chunk)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.embedding.is_(None), Document.status == "active")
            .order_by(Chunk.id)
            .limit(limit)
        )
    ).scalars().all()
    if not rows:
        return 0
    vectors = await embedder.embed([chunk.content for chunk in rows])
    for chunk, vector in zip(rows, vectors, strict=True):
        chunk.embedding = vector
    await db.commit()
    return len(rows)
