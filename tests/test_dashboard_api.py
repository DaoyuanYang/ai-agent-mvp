"""Dashboard read endpoints + ingest contract tests (need PostgreSQL)."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import delete, func, select

from app.api.routers import ingest as ingest_router
from app.core.config import Settings
from app.db.models.agent import AuditLog, User
from app.db.models.biz import (
    Customer,
    CustomerAiQuota,
    CustomerAiQuotaSummary,
    CustomerAssignment,
    CustomerProfile,
)
from app.db.session import dispose_engine, get_session_factory
from app.main import create_app


@pytest.fixture
async def client():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await dispose_engine()


@pytest.fixture
async def sample():
    suffix = uuid.uuid4().hex[:8]
    name = f"测试客户-{suffix}"
    other = f"测试客户-其他-{suffix}"
    open_id = f"ou_{uuid.uuid4().hex[:12]}"
    quota_ids = [f"q1-{suffix}", f"q2-{suffix}"]
    summary_id = f"sum-{suffix}"
    profile_id = f"prof-{suffix}"
    assignment_id = f"asg-{suffix}"

    factory = get_session_factory()
    async with factory() as db:
        c1 = Customer(customer_name=name)
        c2 = Customer(customer_name=other)
        db.add_all([c1, c2])
        await db.flush()
        db.add_all(
            [
                CustomerAiQuota(
                    record_id=quota_ids[0],
                    customer_id=c1.id,
                    customer_name=name,
                    record_date=date(2026, 7, 1),
                    total=1099,
                    miaoda=60,
                    knowledge_qa=40,
                    feishu_project_ai=999,
                    synced_at=datetime(2026, 7, 2, tzinfo=UTC),
                ),
                CustomerAiQuota(
                    record_id=quota_ids[1],
                    customer_id=c1.id,
                    customer_name=name,
                    record_date=date(2026, 7, 2),
                    total=30,
                    miaoda=30,
                    synced_at=datetime(2026, 7, 3, tzinfo=UTC),
                ),
                CustomerProfile(
                    record_id=profile_id,
                    customer_id=c1.id,
                    customer_name=name,
                    industry_l1="互联网",
                    industry_l2="电商",
                ),
                CustomerAiQuotaSummary(
                    record_id=summary_id,
                    customer_id=c1.id,
                    customer_name=name,
                    ai_general_total_quota=Decimal("100000"),
                    ai_general_time_progress=Decimal("50"),
                    ai_general_forecast_progress=Decimal("120"),
                    scrape_time=datetime(2026, 7, 3, tzinfo=UTC),
                ),
                CustomerAssignment(
                    record_id=assignment_id,
                    customer_id=c1.id,
                    customer_name=name,
                    fde_open_id=open_id,
                    fde_name="成员甲",
                ),
            ]
        )
        await db.commit()

    yield {
        "name": name,
        "other": other,
        "open_id": open_id,
        "customer_ids": [c1.id, c2.id],
        "quota_ids": quota_ids,
        "summary_id": summary_id,
        "profile_id": profile_id,
        "assignment_id": assignment_id,
    }

    async with factory() as db:
        await db.execute(delete(CustomerAiQuota).where(CustomerAiQuota.record_id.in_(quota_ids)))
        await db.execute(
            delete(CustomerAiQuotaSummary).where(CustomerAiQuotaSummary.record_id == summary_id)
        )
        await db.execute(
            delete(CustomerAssignment).where(CustomerAssignment.record_id == assignment_id)
        )
        await db.execute(delete(CustomerProfile).where(CustomerProfile.record_id == profile_id))
        await db.execute(
            delete(Customer).where(Customer.customer_name.in_([name, other]))
        )
        user = (
            await db.execute(select(User).where(User.feishu_open_id == open_id))
        ).scalar_one_or_none()
        if user:
            await db.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
            await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


async def _login(client, name: str, role: str, open_id: str | None = None) -> None:
    body = {"name": name, "role": role}
    if open_id:
        body["open_id"] = open_id
    response = await client.post("/api/auth/dev-login", json=body)
    assert response.status_code == 200


async def test_customer_dashboard_matches_legacy_shape(client, sample, alias_lookup):
    alias = await alias_lookup(sample["name"], None)
    await _login(client, f"管理员-{uuid.uuid4().hex[:6]}", "admin")
    response = await client.get(f"/api/dashboard/customers/{alias}")
    assert response.status_code == 200
    data = response.json()

    assert data["customer"] == {"id": alias, "name": alias}
    assert sample["name"] not in response.text
    assert data["dates"] == ["2026-07-01", "2026-07-02"]
    assert data["kpi"] == {"totalAll": 130, "avgDaily": 65, "days": 2, "productCount": 2}
    assert data["peakDay"] == {"date": "2026-07-01", "total": 100}
    assert data["series"][0]["name"] == "妙搭"
    assert data["series"][0]["data"] == [60, 30]
    assert data["series"][0]["total"] == 90
    assert data["topProducts"][0] == {"name": "妙搭", "total": 90, "ratio": 69.23}
    # Reflects the whole table, so on a clean CI database it is the sample's max
    # while a local seeded run sees the imported snapshot's max. Only assert shape.
    assert data["dataMaxDate"]
    assert data["syncedAt"] is not None

    names = [s["name"] for s in data["series"]]
    assert "飞书项目 AI" not in names  # legacy: stored but not charted


async def test_customer_dashboard_range_filter(client, sample, alias_lookup):
    alias = await alias_lookup(sample["name"], None)
    await _login(client, f"管理员-{uuid.uuid4().hex[:6]}", "admin")
    response = await client.get(
        f"/api/dashboard/customers/{alias}",
        params={"from": "2026-07-02", "to": "2026-07-09"},
    )
    data = response.json()
    assert data["dates"] == ["2026-07-02"]
    assert data["kpi"]["totalAll"] == 30

    empty = await client.get(
        f"/api/dashboard/customers/{alias}",
        params={"from": "2026-01-01", "to": "2026-01-02"},
    )
    assert empty.status_code == 200
    assert empty.json()["dates"] == []
    assert empty.json()["kpi"]["totalAll"] == 0


async def test_quota_summary_payload(client, sample, alias_lookup):
    alias = await alias_lookup(sample["name"], None)
    await _login(client, f"管理员-{uuid.uuid4().hex[:6]}", "admin")
    response = await client.get(f"/api/dashboard/customers/{alias}/quota-summary")
    data = response.json()["data"]
    assert data["customerName"] == alias
    assert sample["name"] not in response.text
    assert data["aiGeneral"]["totalQuota"] == "100000"
    assert data["aiGeneral"]["currentProgress"] == 60
    assert data["maxForecastProgress"] == 120
    assert data["maxBurnRate"] == 2.4
    assert data["ailySpecial"] is None


async def test_compare_and_scope_for_member(client, sample, alias_lookup):
    member_name = f"成员-{uuid.uuid4().hex[:6]}"
    await _login(client, member_name, "member", open_id=sample["open_id"])

    scope = {sample["customer_ids"][0]}
    alias = await alias_lookup(sample["name"], scope)
    other_alias = await alias_lookup(sample["other"], scope)

    customers = (await client.get("/api/dashboard/customers")).json()["customers"]
    assert [c["name"] for c in customers] == [alias]
    assert customers[0]["industries"] == {"l1": "互联网", "l2": "电商"}

    forbidden = await client.get(f"/api/dashboard/customers/{other_alias}")
    assert forbidden.status_code == 404

    compare = (
        await client.get(
            "/api/dashboard/compare", params={"names": f"{alias},{other_alias}"}
        )
    ).json()
    entries = {c["name"]: c for c in compare["customers"]}
    # Legacy compare sums the stored `total` column (1099 + 30), not product columns.
    assert entries[alias]["kpi"] == {"totalAll": 1129, "avgDaily": 564, "days": 2}
    assert entries[other_alias]["dates"] == []
    assert compare["dataMaxDate"]
    assert sample["name"] not in str(compare)
    assert sample["other"] not in str(compare)

    mine = (await client.get("/api/my-customers")).json()
    assert len(mine) == 1
    assert mine[0]["customerName"] == alias
    assert mine[0]["myRoles"] == ["FDE"]
    assert mine[0]["industries"] == {"l1": "互联网", "l2": "电商"}
    assert mine[0]["quotaSummary"]["severity"] == "destructive"


async def test_csv_export_source_payload_is_masked(client, sample, alias_lookup):
    """CSV is built client-side from these payloads; assert the source is masked."""

    alias = await alias_lookup(sample["name"], None)
    other_alias = await alias_lookup(sample["other"], None)
    await _login(client, f"管理员-{uuid.uuid4().hex[:6]}", "admin")

    dashboard = (await client.get(f"/api/dashboard/customers/{alias}")).json()
    assert dashboard["customer"]["name"] == alias
    product_names = {series["name"] for series in dashboard["series"]}
    assert sample["name"] not in product_names
    assert sample["name"] not in str(dashboard["topProducts"])

    compare = (
        await client.get("/api/dashboard/compare", params={"names": f"{alias},{other_alias}"})
    ).json()
    assert {entry["name"] for entry in compare["customers"]} == {alias, other_alias}
    assert sample["name"] not in str(compare)
    assert sample["other"] not in str(compare)


async def test_overview_aggregate(client, sample):
    await _login(client, f"管理员-{uuid.uuid4().hex[:6]}", "admin")
    response = await client.get("/api/dashboard/overview")
    body = response.json()
    assert body["customer"]["name"] == "📊 全部客户合计"
    assert body["kpi"]["totalAll"] > 0
    assert body["dataMaxDate"]


async def test_ingest_token_enforced(client, monkeypatch):
    monkeypatch.setattr(
        ingest_router, "get_settings", lambda: Settings(ingest_token="ingest-secret")
    )
    denied = await client.post("/api/ingest/quota", json={"records": []})
    assert denied.status_code == 401
    allowed = await client.post(
        "/api/ingest/quota",
        json={"records": []},
        headers={"Authorization": "Bearer ingest-secret"},
    )
    assert allowed.status_code == 200
    assert allowed.json()["stats"]["received"] == 0


async def test_ingest_quota_insert_then_cross_source_merge(client):
    suffix = uuid.uuid4().hex[:8]
    name = f"测试客户-推送-{suffix}"
    first_id = f"c360_{suffix}"
    second_id = f"feishu_{suffix}"
    try:
        first = await client.post(
            "/api/ingest/quota",
            json={
                "source": "c360",
                "records": [
                    {
                        "recordId": first_id,
                        "customerName": name,
                        "recordDate": "2026-07-15",
                        "total": 50,
                        "miaoda": 50,
                    }
                ],
            },
        )
        assert first.status_code == 200
        stats = first.json()["stats"]
        assert stats["inserted"] == 1 and stats["updated"] == 0

        second = await client.post(
            "/api/ingest/quota",
            json={
                "source": "feishu",
                "records": [
                    {
                        "recordId": second_id,
                        "customerName": name,
                        "recordDate": "2026-07-15",
                        "total": 80,
                        "miaoda": 80,
                    }
                ],
            },
        )
        assert second.status_code == 200
        assert second.json()["stats"]["updated"] == 1

        factory = get_session_factory()
        async with factory() as db:
            rows = (
                await db.execute(
                    select(CustomerAiQuota).where(CustomerAiQuota.customer_name == name)
                )
            ).scalars().all()
            assert len(rows) == 1
            assert rows[0].record_id == first_id
            assert rows[0].total == 80
            assert rows[0].miaoda == 80
    finally:
        factory = get_session_factory()
        async with factory() as db:
            await db.execute(delete(CustomerAiQuota).where(CustomerAiQuota.customer_name == name))
            await db.execute(delete(Customer).where(Customer.customer_name == name))
            await db.commit()


async def test_ingest_quota_summary_upsert(client):
    suffix = uuid.uuid4().hex[:8]
    name = f"测试客户-快照-{suffix}"
    record_id = f"summary_{suffix}"
    payload = {
        "source": "c360",
        "records": [
            {
                "recordId": record_id,
                "customerName": name,
                "aiGeneralTotalQuota": "1000",
                "aiGeneralTimeProgress": "40",
                "aiGeneralForecastProgress": "80",
                "scrapeTime": "2026-07-16T08:00:00Z",
            }
        ],
    }
    try:
        first = await client.post("/api/ingest/quota-summary", json=payload)
        assert first.status_code == 200
        assert first.json()["stats"]["inserted"] == 1

        again = await client.post("/api/ingest/quota-summary", json=payload)
        assert again.json()["stats"]["updated"] == 1

        factory = get_session_factory()
        async with factory() as db:
            count = (
                await db.execute(
                    select(func.count()).select_from(CustomerAiQuotaSummary).where(
                        CustomerAiQuotaSummary.customer_name == name
                    )
                )
            ).scalar_one()
            assert count == 1
            row = (
                await db.execute(
                    select(CustomerAiQuotaSummary).where(
                        CustomerAiQuotaSummary.record_id == record_id
                    )
                )
            ).scalar_one()
            assert float(row.ai_general_forecast_progress) == 80.0
    finally:
        factory = get_session_factory()
        async with factory() as db:
            await db.execute(
                delete(CustomerAiQuotaSummary).where(
                    CustomerAiQuotaSummary.customer_name == name
                )
            )
            await db.execute(delete(Customer).where(Customer.customer_name == name))
            await db.commit()


async def test_ingest_assignments_grants_scope(client):
    suffix = uuid.uuid4().hex[:8]
    name = f"测试客户-分配-{suffix}"
    open_id = f"ou_{uuid.uuid4().hex[:12]}"
    record_id = f"asg_{suffix}"
    await _login(client, f"成员-{suffix}", "member", open_id=open_id)
    try:
        first = await client.post(
            "/api/ingest/assignments",
            json={
                "source": "c360",
                "records": [
                    {
                        "recordId": record_id,
                        "customerName": name,
                        "fdeOpenId": open_id,
                        "fdeName": f"成员-{suffix}",
                    }
                ],
            },
        )
        assert first.status_code == 200
        assert first.json()["stats"]["inserted"] == 1

        customers_response = await client.get("/api/dashboard/customers")
        customers = customers_response.json()["customers"]
        assert len(customers) == 1
        assert customers[0]["name"] != name
        assert "有限公司" in customers[0]["name"]
        assert name not in customers_response.text

        again = await client.post(
            "/api/ingest/assignments",
            json={
                "source": "c360",
                "records": [
                    {
                        "recordId": record_id,
                        "customerName": name,
                        "fdeOpenId": open_id,
                        "fdeName": f"成员-{suffix}",
                        "csmName": "CSM-甲",
                    }
                ],
            },
        )
        assert again.json()["stats"]["updated"] == 1

        factory = get_session_factory()
        async with factory() as db:
            assignment = (
                await db.execute(
                    select(CustomerAssignment).where(CustomerAssignment.record_id == record_id)
                )
            ).scalar_one()
            assert assignment.csm_name == "CSM-甲"
    finally:
        factory = get_session_factory()
        async with factory() as db:
            await db.execute(
                delete(CustomerAssignment).where(CustomerAssignment.record_id == record_id)
            )
            await db.execute(delete(Customer).where(Customer.customer_name == name))
            user = (
                await db.execute(select(User).where(User.feishu_open_id == open_id))
            ).scalar_one_or_none()
            if user:
                await db.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
                await db.execute(delete(User).where(User.id == user.id))
            await db.commit()
