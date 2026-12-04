from fastapi.testclient import TestClient

from app.api.routers import health
from app.main import create_app

client = TestClient(create_app())


def _ok(detail="stub"):
    async def _check():
        return {"ok": True, "detail": detail}

    return _check


def _fail(detail="boom"):
    async def _check():
        return {"ok": False, "detail": detail}

    return _check


def test_health_reports_all_components(monkeypatch):
    monkeypatch.setattr(health, "check_db", _ok())
    monkeypatch.setattr(health, "check_redis", _ok())
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert set(body["components"]) == {"db", "redis", "llm", "embedding"}


def test_health_degrades_without_failing(monkeypatch):
    monkeypatch.setattr(health, "check_db", _fail())
    monkeypatch.setattr(health, "check_redis", _ok())
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "degraded"
    assert r.json()["components"]["db"]["ok"] is False


def test_readyz_503_when_db_down(monkeypatch):
    monkeypatch.setattr(health, "check_db", _fail())
    monkeypatch.setattr(health, "check_redis", _ok())
    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["ready"] is False


def test_healthz_liveness():
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"ok": True}
