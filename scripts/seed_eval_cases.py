"""Seed the RAG evaluation set (v1: 40 customer-overview + 10 topic questions).

Golden labels are `documents.source_key`, picked deterministically from the
indexed corpus so the baseline is reproducible.

    uv run python -m scripts.seed_eval_cases
"""

import asyncio

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.models.agent import Document, EvalCase
from app.db.session import dispose_engine, get_session_factory

CUSTOMER_TEMPLATES = (
    "{name} 的客户全景情况如何？",
    "{name} 目前的 AI 使用现状和下一步机会是什么？",
    "{name} 有哪些关键人、风险点和续约情况？",
    "{name} 的业务模式、组织架构和合作历史是怎样的？",
)
TOPIC_QUESTION = "《{title}》有哪些核心结论、方法和数据？"


def _evenly(rows: list, count: int) -> list:
    if len(rows) <= count:
        return rows
    step = len(rows) / count
    return [rows[int(index * step)] for index in range(count)]


async def main() -> int:
    factory = get_session_factory()
    async with factory() as db:
        customer_docs = (
            await db.execute(
                select(Document)
                .where(Document.status == "active", Document.doc_type == "customer_overview")
                .order_by(Document.customer_name_raw)
            )
        ).scalars().all()
        topic_docs = (
            await db.execute(
                select(Document)
                .where(Document.status == "active", Document.doc_type.in_(("topic", "report")))
                .order_by(Document.source_key)
            )
        ).scalars().all()

        if not customer_docs:
            print("no customer_overview documents indexed yet; run index_knowledge first")
            return 1

        cases: list[dict] = []
        for index, document in enumerate(_evenly(list(customer_docs), 40), start=1):
            name = document.customer_name_raw or document.title
            cases.append(
                {
                    "id": f"cust-{index:02d}",
                    "category": "customer",
                    "question": CUSTOMER_TEMPLATES[(index - 1) % len(CUSTOMER_TEMPLATES)].format(
                        name=name
                    ),
                    "customer_name": document.customer_name_raw,
                    "expected_sources": {"source_keys": [document.source_key]},
                }
            )
        for index, document in enumerate(_evenly(list(topic_docs), 10), start=1):
            cases.append(
                {
                    "id": f"topic-{index:02d}",
                    "category": "topic",
                    "question": TOPIC_QUESTION.format(title=document.title),
                    "customer_name": None,
                    "expected_sources": {"source_keys": [document.source_key]},
                }
            )

        stmt = pg_insert(EvalCase).values(cases)
        stmt = stmt.on_conflict_do_update(
            index_elements=[EvalCase.id],
            set_={
                "category": stmt.excluded.category,
                "question": stmt.excluded.question,
                "customer_name": stmt.excluded.customer_name,
                "expected_sources": stmt.excluded.expected_sources,
            },
        )
        await db.execute(stmt)
        await db.commit()
        print(f"seeded {len(cases)} eval cases ({len(customer_docs)} customer docs in corpus)")
    await dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
