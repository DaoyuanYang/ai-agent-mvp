"""RAG pipeline tests: chunker, indexer, hybrid search permissions, API."""

import uuid

import httpx
import pytest
from sqlalchemy import delete, func, select

from app.db.models.agent import Chunk, Document
from app.db.models.biz import Customer, CustomerAssignment
from app.db.session import dispose_engine, get_session_factory
from app.main import create_app
from app.rag.chunker import chunk_markdown
from app.rag.embedder import Embedder, EmbeddingError
from app.rag.indexer import index_local_documents
from app.rag.loader import LoadedDocument
from app.rag.retriever import hybrid_search

SENTENCE = "鑫企点为客户提供 AI 用量分析与额度运营支持，覆盖妙搭、知识问答与智能纪要等产品。"


def test_chunker_keeps_heading_path_and_bounds():
    markdown = "# 客户全景文档\n开场段落。\n## 业务模式\n" + SENTENCE * 60 + "\n## 风险\n短期风险较低。"
    chunks = chunk_markdown(markdown)
    assert chunks
    assert any(chunk.section_path and "业务模式" in chunk.section_path for chunk in chunks)
    assert any(chunk.section_path and "风险" in chunk.section_path for chunk in chunks)
    assert all(chunk.token_count <= 800 for chunk in chunks)
    assert sum(1 for chunk in chunks if "业务模式" in (chunk.section_path or "")) >= 2


def test_chunker_empty_and_tiny_input():
    assert chunk_markdown("") == []
    chunks = chunk_markdown("# 标题\n一句话。")
    assert len(chunks) == 1
    assert chunks[0].section_path == "标题"


@pytest.fixture
async def client():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await dispose_engine()


@pytest.fixture
async def kb():
    suffix = uuid.uuid4().hex[:8]
    token = f"ZLQ{suffix}"
    open_id = f"ou_{suffix}"
    name_a = f"知识库客户甲-{suffix}"
    name_b = f"知识库客户乙-{suffix}"

    factory = get_session_factory()
    async with factory() as db:
        customer_a = Customer(customer_name=name_a)
        customer_b = Customer(customer_name=name_b)
        db.add_all([customer_a, customer_b])
        await db.flush()
        db.add(
            CustomerAssignment(
                record_id=f"kb-asg-{suffix}",
                customer_id=customer_a.id,
                customer_name=name_a,
                fde_name="知识库成员",
                fde_open_id=open_id,
            )
        )
        await db.commit()

        docs = [
            LoadedDocument(
                source_type="local_md",
                source_key=f"test/{suffix}/a.md",
                title=f"{name_a} · 客户全景文档",
                doc_type="customer_overview",
                visibility="customer",
                customer_name_raw=name_a,
                content=f"# {name_a}\n## 用量\n{token} 妙搭用量持续增长。\n## 风险\n续约风险偏低。",
                content_hash=f"hash-a-{suffix}",
            ),
            LoadedDocument(
                source_type="local_md",
                source_key=f"test/{suffix}/b.md",
                title=f"{name_b} · 客户全景文档",
                doc_type="customer_overview",
                visibility="customer",
                customer_name_raw=name_b,
                content=f"# {name_b}\n## 用量\n{token} 知识问答使用增长。",
                content_hash=f"hash-b-{suffix}",
            ),
            LoadedDocument(
                source_type="local_md",
                source_key=f"test/{suffix}/team.md",
                title="团队方法论",
                doc_type="topic",
                visibility="team",
                content=f"# 团队方法论\n## 额度运营\n{token} 额度 burn rate 判断标准。",
                content_hash=f"hash-team-{suffix}",
            ),
        ]
        stats = await index_local_documents(
            db, docs, embedder=Embedder(provider="fake"), prune=False
        )
        yield {
            "suffix": suffix,
            "token": token,
            "open_id": open_id,
            "name_a": name_a,
            "name_b": name_b,
            "customer_a_id": customer_a.id,
            "customer_b_id": customer_b.id,
            "stats": stats,
        }

        await db.execute(delete(Document).where(Document.source_key.like(f"test/{suffix}/%")))
        await db.execute(delete(CustomerAssignment).where(CustomerAssignment.record_id == f"kb-asg-{suffix}"))
        await db.execute(delete(Customer).where(Customer.id.in_([customer_a.id, customer_b.id])))
        await db.commit()
    await dispose_engine()


async def _login(client: httpx.AsyncClient, name: str, role: str, open_id: str | None = None):
    response = await client.post(
        "/api/auth/dev-login", json={"name": name, "role": role, "open_id": open_id}
    )
    assert response.status_code == 200
    return response


async def test_indexer_is_incremental(kb):
    factory = get_session_factory()
    async with factory() as db:
        doc = (
            await db.execute(
                select(Document).where(Document.source_key == f"test/{kb['suffix']}/a.md")
            )
        ).scalar_one()
        chunk_count = (
            await db.execute(
                select(func.count()).select_from(Chunk).where(Chunk.document_id == doc.id)
            )
        ).scalar_one()
        assert chunk_count >= 2
        assert kb["stats"].docs_indexed == 3
        assert kb["stats"].embedded == kb["stats"].chunks_written

        stats = await index_local_documents(
            db,
            [
                LoadedDocument(
                    source_type="local_md",
                    source_key=doc.source_key,
                    title=doc.title,
                    doc_type=doc.doc_type,
                    visibility=doc.visibility,
                    customer_name_raw=doc.customer_name_raw,
                    content="unchanged",
                    content_hash=doc.content_hash,
                )
            ],
            embedder=Embedder(provider="fake"),
            prune=False,
        )
        assert stats.docs_skipped == 1


async def test_embedding_failure_keeps_keyword_search(kb):
    factory = get_session_factory()
    suffix = kb["suffix"]
    async with factory() as db:
        class Boom(Embedder):
            async def embed(self, texts):
                raise EmbeddingError("boom")

            async def embed_one(self, text):
                raise EmbeddingError("boom")

        doc = LoadedDocument(
            source_type="local_md",
            source_key=f"test/{suffix}/noembed.md",
            title="无向量文档",
            doc_type="topic",
            visibility="team",
            content=f"# 无向量\n{suffix} 关键词兜底文档，讨论 LangGraph 审批。",
            content_hash=f"noembed-{suffix}",
        )
        stats = await index_local_documents(db, [doc], embedder=Boom(provider="fake"), prune=False)
        assert stats.embedding_failed_docs == 1

        hits = await hybrid_search(db, f"{suffix} 审批", scope=None, limit=5, embedder=Boom(provider="fake"))
        assert any("无向量文档" == hit.title for hit in hits)


async def test_search_respects_customer_scope(client, kb, monkeypatch, alias_lookup):
    from app.rag import retriever as retriever_module

    monkeypatch.setattr(
        retriever_module, "Embedder", lambda: Embedder(provider="fake")
    )

    member_scope = {kb["customer_a_id"]}
    alias_a = await alias_lookup(kb["name_a"], member_scope)
    alias_b_for_member = await alias_lookup(kb["name_b"], member_scope)

    await _login(client, f"知识库成员-{kb['suffix']}", "member", open_id=kb["open_id"])
    response = await client.get("/api/knowledge/search", params={"q": kb["token"]})
    assert response.status_code == 200
    titles = [item["title"] for item in response.json()["results"]]
    assert any(alias_a in title for title in titles)
    assert any("团队方法论" == title for title in titles)
    assert not any(alias_b_for_member in title for title in titles)
    assert kb["name_a"] not in response.text
    assert kb["name_b"] not in response.text

    documents = (await client.get("/api/knowledge/documents")).json()
    keys = [item["sourceKey"] for item in documents["items"]]
    assert f"test/{kb['suffix']}/a.md" in keys
    assert f"test/{kb['suffix']}/team.md" in keys
    assert f"test/{kb['suffix']}/b.md" not in keys

    await _login(client, f"知识库管理员-{kb['suffix']}", "admin")
    admin_hits = (await client.get("/api/knowledge/search", params={"q": kb["token"]})).json()
    admin_titles = [item["title"] for item in admin_hits["results"]]
    alias_b = await alias_lookup(kb["name_b"], None)
    assert any(alias_b in title for title in admin_titles)
    assert kb["name_b"] not in str(admin_hits)

    stats = (await client.get("/api/knowledge/stats")).json()
    assert stats["documents"] >= 3
    assert stats["chunks"] >= stats["embeddedChunks"] >= 1


async def test_delete_document_admin_only(client, kb, monkeypatch):
    from app.rag import retriever as retriever_module

    monkeypatch.setattr(retriever_module, "Embedder", lambda: Embedder(provider="fake"))

    await _login(client, f"知识库成员-{kb['suffix']}", "member", open_id=kb["open_id"])
    documents = (await client.get("/api/knowledge/documents")).json()["items"]
    target = next(item for item in documents if item["sourceKey"] == f"test/{kb['suffix']}/team.md")
    forbidden = await client.delete(f"/api/knowledge/documents/{target['id']}")
    assert forbidden.status_code == 403

    await _login(client, f"知识库管理员-{kb['suffix']}", "admin")
    ok = await client.delete(f"/api/knowledge/documents/{target['id']}")
    assert ok.status_code == 200
    remaining = (await client.get("/api/knowledge/documents")).json()["items"]
    assert all(item["sourceKey"] != f"test/{kb['suffix']}/team.md" for item in remaining)
