"""Auth/RBAC integration tests (need PostgreSQL)."""

import uuid

import httpx
import pytest
import respx
from sqlalchemy import delete, select

from app.api.routers import auth as auth_router
from app.auth.feishu import TOKEN_URL, USERINFO_URL
from app.core.config import Settings
from app.core.security import create_state_token
from app.db.models.agent import AuditLog, User
from app.db.models.biz import Customer, CustomerAssignment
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
async def cleanup():
    created = {"users": [], "customers": [], "assignments": []}
    yield created
    factory = get_session_factory()
    async with factory() as db:
        if created["assignments"]:
            await db.execute(
                delete(CustomerAssignment).where(
                    CustomerAssignment.record_id.in_(created["assignments"])
                )
            )
        if created["customers"]:
            await db.execute(delete(Customer).where(Customer.id.in_(created["customers"])))
        if created["users"]:
            await db.execute(delete(User).where(User.id.in_(created["users"])))
            await db.execute(
                delete(AuditLog).where(AuditLog.actor_id.in_(created["users"]))
            )
        await db.commit()


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _create_user_scope(open_id: str, name: str, role: str) -> uuid.UUID:
    factory = get_session_factory()
    async with factory() as db:
        user = User(feishu_open_id=open_id, name=name, role=role)
        db.add(user)
        await db.commit()
        await db.refresh(user)
        return user.id


async def _create_customer_with_assignment(
    customer_name: str, assignment_id: str, *, fde_open_id: str | None = None
) -> tuple[uuid.UUID, uuid.UUID]:
    factory = get_session_factory()
    async with factory() as db:
        customer = Customer(customer_name=customer_name)
        db.add(customer)
        await db.flush()
        assignment = CustomerAssignment(
            record_id=assignment_id,
            customer_id=customer.id,
            customer_name=customer_name,
            fde_open_id=fde_open_id,
        )
        db.add(assignment)
        await db.commit()
        return customer.id, customer.id


async def test_unauthenticated_me_returns_401(client):
    r = await client.get("/api/me")
    assert r.status_code == 401


async def test_dev_login_sets_session_and_me(client, cleanup):
    name = _unique("dev")
    r = await client.post("/api/auth/dev-login", json={"name": name, "role": "admin"})
    assert r.status_code == 200
    assert "xq_at" in r.cookies
    me = await client.get("/api/me")
    assert me.status_code == 200
    body = me.json()
    assert body["user"]["name"] == name
    assert body["user"]["role"] == "admin"
    assert body["scope"]["all"] is True

    factory = get_session_factory()
    async with factory() as db:
        user = (
            await db.execute(select(User).where(User.feishu_open_id == f"dev:{name}"))
        ).scalar_one()
        cleanup["users"].append(user.id)


async def test_dev_login_disabled_in_production(client, monkeypatch):
    monkeypatch.setattr(auth_router, "get_settings", lambda: Settings(app_env="production"))
    r = await client.post("/api/auth/dev-login", json={"name": "prod", "role": "admin"})
    assert r.status_code == 404


async def test_member_sees_only_assigned_customers(client, cleanup):
    name = _unique("member")
    open_id = f"ou_{uuid.uuid4().hex[:12]}"
    r = await client.post(
        "/api/auth/dev-login", json={"name": name, "open_id": open_id, "role": "member"}
    )
    assert r.status_code == 200

    assigned_name = _unique("客户已分配")
    other_name = _unique("客户未分配")
    cid_assigned, _ = await _create_customer_with_assignment(
        assigned_name, _unique("asg"), fde_open_id=open_id
    )
    cid_other, _ = await _create_customer_with_assignment(other_name, _unique("asg"))
    cleanup["customers"].extend([cid_assigned, cid_other])
    cleanup["assignments"].extend(
        [
            (await _assignment_ids(cid_assigned))[0],
            (await _assignment_ids(cid_other))[0],
        ]
    )

    me = (await client.get("/api/me")).json()
    assert me["scope"]["all"] is False
    assert me["scope"]["customer_count"] == 1

    customers_response = await client.get("/api/me/customers")
    customers = customers_response.json()["customers"]
    names = {c["name"] for c in customers}
    assert len(names) == 1
    assert assigned_name not in names
    assert any("有限公司" in name for name in names)
    assert assigned_name not in customers_response.text
    assert other_name not in customers_response.text

    factory = get_session_factory()
    async with factory() as db:
        user = (
            await db.execute(select(User).where(User.feishu_open_id == open_id))
        ).scalar_one()
        cleanup["users"].append(user.id)


async def _assignment_ids(customer_id: uuid.UUID) -> list[str]:
    factory = get_session_factory()
    async with factory() as db:
        return (
            await db.execute(
                select(CustomerAssignment.record_id).where(
                    CustomerAssignment.customer_id == customer_id
                )
            )
        ).scalars().all()


@respx.mock
async def test_feishu_oauth_callback_creates_user(client, monkeypatch, cleanup):
    fake = Settings(
        feishu_app_id="cli_test",
        feishu_app_secret="secret_test",
        feishu_redirect_uri="http://test/api/auth/feishu/callback",
    )
    monkeypatch.setattr(auth_router, "get_settings", lambda: fake)
    monkeypatch.setattr("app.auth.feishu.get_settings", lambda: fake)

    open_id = f"ou_{uuid.uuid4().hex[:12]}"
    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(200, json={"code": 0, "access_token": "u-token"})
    )
    respx.get(USERINFO_URL).mock(
        return_value=httpx.Response(
            200,
            json={"code": 0, "data": {"open_id": open_id, "name": "飞书用户"}},
        )
    )
    state = create_state_token()
    r = await client.get(
        "/api/auth/feishu/callback",
        params={"code": "c", "state": state},
        follow_redirects=False,
    )
    assert r.status_code == 302
    assert "xq_at" in r.cookies
    me = (await client.get("/api/me")).json()
    assert me["user"]["name"] == "飞书用户"
    assert me["user"]["role"] == "member"

    factory = get_session_factory()
    async with factory() as db:
        user = (
            await db.execute(select(User).where(User.feishu_open_id == open_id))
        ).scalar_one()
        cleanup["users"].append(user.id)


async def test_feishu_callback_rejects_bad_state(client, monkeypatch):
    fake = Settings(feishu_app_id="cli_test", feishu_app_secret="secret_test")
    monkeypatch.setattr(auth_router, "get_settings", lambda: fake)
    monkeypatch.setattr("app.auth.feishu.get_settings", lambda: fake)
    r = await client.get(
        "/api/auth/feishu/callback",
        params={"code": "c", "state": "not-a-token"},
        follow_redirects=False,
    )
    assert r.status_code == 400
