"""Health and readiness endpoints.

`/api/health` is informational: it always returns 200 and reports each
component. `/readyz` fails with 503 when a hard dependency is down.
"""

from fastapi import APIRouter, Response

from app.core.config import get_settings
from app.db.session import check_db, check_redis

router = APIRouter(tags=["health"])
root_router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict:
    settings = get_settings()
    db = await check_db()
    redis = await check_redis()
    return {
        "status": "ok" if db["ok"] and redis["ok"] else "degraded",
        "env": settings.app_env,
        "components": {
            "db": db,
            "redis": redis,
            "llm": {
                "ok": bool(settings.llm_api_key),
                "detail": settings.llm_model_default if settings.llm_api_key else "not configured",
            },
            "embedding": {
                "ok": bool(settings.embedding_base_url),
                "detail": f"{settings.embedding_provider}:{settings.embedding_model}",
            },
        },
    }


@root_router.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}


@root_router.get("/readyz")
async def readyz(response: Response) -> dict:
    db = await check_db()
    redis = await check_redis()
    ok = db["ok"] and redis["ok"]
    if not ok:
        response.status_code = 503
    return {"ready": ok, "db": db, "redis": redis}
