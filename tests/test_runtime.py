"""Runtime seam: default selection, fallback, stop and the status endpoint."""

import uuid

import httpx
import pytest
from sqlalchemy import delete

from app.agent import runtime as runtime_module
from app.agent.cancellation import clear, register
from app.agent.runtime import NativeRuntime, get_runtime, runtime_status
from app.core.config import Settings
from app.db.models.agent import User
from app.db.session import dispose_engine, get_session_factory
from app.main import create_app


def test_default_runtime_is_native(monkeypatch):
    monkeypatch.setattr(runtime_module, "get_settings", lambda: Settings(agent_runtime="native"))

    assert get_runtime().name == "native"
    status = runtime_status()
    assert status["runtime"] == "native"
    assert status["requested"] == "native"
    assert status["default"] == "native"
    assert status["available"] is True
    assert status["supported"] == ["native"]
    assert status["capabilities"] == {
        "streaming": True,
        "citations": True,
        "charts": True,
        "approval": True,
        "usage": True,
        "stop": True,
        "disconnect_persisted": True,
    }


def test_unknown_runtime_falls_back_to_native(monkeypatch):
    monkeypatch.setattr(runtime_module, "get_settings", lambda: Settings(agent_runtime="dsh"))

    assert get_runtime().name == "native"
    status = runtime_status()
    assert status["runtime"] == "native"
    assert status["requested"] == "dsh"
    assert status["available"] is False


async def test_native_runtime_stop_uses_cancel_registry():
    run_id = uuid.uuid4()
    event = register(run_id)
    try:
        assert await NativeRuntime().stop(run_id) is True
        assert event.is_set()
        assert await NativeRuntime().stop(uuid.uuid4()) is False
    finally:
        clear(run_id)


@pytest.fixture
async def client():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await dispose_engine()


async def test_runtime_endpoint_requires_auth(client):
    r = await client.get("/api/agent/runtime")
    assert r.status_code == 401


async def test_runtime_endpoint_reports_native(client, monkeypatch):
    monkeypatch.setattr(runtime_module, "get_settings", lambda: Settings(agent_runtime="native"))
    name = f"runtime-{uuid.uuid4().hex[:8]}"
    login = await client.post("/api/auth/dev-login", json={"name": name, "role": "admin"})
    assert login.status_code == 200
    try:
        r = await client.get("/api/agent/runtime")
        assert r.status_code == 200
        body = r.json()
        assert body["runtime"] == "native"
        assert body["available"] is True
        assert body["capabilities"]["streaming"] is True
    finally:
        factory = get_session_factory()
        async with factory() as db:
            await db.execute(delete(User).where(User.feishu_open_id == f"dev:{name}"))
            await db.commit()
