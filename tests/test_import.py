from datetime import date
from pathlib import Path

import pytest

from scripts.import_dashboard import (
    MOCK_NAME,
    dedup,
    load_bundle,
    pg_array,
    preflight,
    reconcile_products,
)


def test_pg_array_parses_literal():
    assert pg_array("{深圳市汉森软件股份有限公司}") == ["深圳市汉森软件股份有限公司"]
    assert pg_array("{}") == []
    assert pg_array("") == []


def test_dedup_prefers_latest_timestamp():
    rows = [
        {"id": "a", "t": "2026-01-01T00:00:00", "v": 1},
        {"id": "a", "t": "2026-02-01T00:00:00", "v": 2},
        {"id": "b", "t": "2026-01-01T00:00:00", "v": 3},
    ]
    out = dedup(rows, key_fn=lambda r: r["id"], time_key="t")
    assert {r["id"]: r["v"] for r in out} == {"a": 2, "b": 3}


def test_reconcile_flags_large_gap():
    quota = [
        {"total": 100, "bitable_ai": 100},
        {"total": 100, "bitable_ai": 10},
        {"total": 0, "bitable_ai": 0},
    ]
    # patch missing product columns to None
    for r in quota:
        for col in (
            "miaoda", "doc_ai_summary", "smart_minutes", "knowledge_qa", "feishu_openclaw",
            "feishu_apaas", "aily_pro", "aily_dedicated", "aily_app", "aily_companion",
            "aily_agent", "feishu_project_ai",
        ):
            r.setdefault(col, None)
    stats = reconcile_products(quota)
    assert stats["rows"] == 3
    assert stats["mismatched_gt5pct"] == 1


def test_mock_name_gate():
    assert MOCK_NAME.match("客户A001")
    assert MOCK_NAME.match("测试客户")
    assert not MOCK_NAME.match("深圳市汉森软件股份有限公司")


def test_snapshot_bundle_reconciles(snapshot_dir):
    """End-to-end clean/dedup over the real 2026-07-17 snapshot."""
    bundle = load_bundle(Path(snapshot_dir))
    stats = preflight(bundle)
    assert stats["customers"] == 344
    assert stats["quota_rows"] == 107745
    assert stats["quota_total"] == 32667955
    assert stats["mock_names"] == []
    assert stats["product_reconcile"]["mismatched_gt5pct"] == 0
    assert stats["quota_max_date"] == "2026-07-14"
    assert len(stats["orphan_customers"]) == 22


@pytest.mark.integration
def test_database_matches_snapshot():
    """Requires a live PostgreSQL with the snapshot imported."""
    import asyncio

    from sqlalchemy import func, select, text
    from sqlalchemy.exc import OperationalError

    from app.db.models.biz import Customer, CustomerAiQuota
    from app.db.session import dispose_engine, get_engine

    async def run():
        engine = get_engine()
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except OperationalError:
            await dispose_engine()
            pytest.skip("PostgreSQL unavailable")
        async with engine.connect() as conn:
            rows = (await conn.execute(select(func.count()).select_from(CustomerAiQuota))).scalar_one()
            total = (
                await conn.execute(select(func.coalesce(func.sum(CustomerAiQuota.total), 0)))
            ).scalar_one()
            customers = (await conn.execute(select(func.count()).select_from(Customer))).scalar_one()
            dup = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM (SELECT customer_id, record_date FROM "
                        "biz.customer_ai_quota GROUP BY 1,2 HAVING count(*) > 1) d"
                    )
                )
            ).scalar_one()
            max_date = (
                await conn.execute(select(func.max(CustomerAiQuota.record_date)))
            ).scalar_one()
        await dispose_engine()
        return rows, total, customers, dup, max_date

    rows, total, customers, dup, max_date = asyncio.run(run())
    if rows == 0:
        pytest.skip("biz.customer_ai_quota is empty; import the snapshot to run this check")
    assert rows == 107745
    assert total == 32667955
    assert customers == 366
    assert dup == 0
    assert max_date == date(2026, 7, 14)
