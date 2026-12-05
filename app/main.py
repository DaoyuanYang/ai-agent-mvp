"""FastAPI application factory."""

from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routers import (
    agent,
    approvals,
    auth,
    chat,
    dashboard,
    health,
    ingest,
    knowledge,
    ops,
)
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.session import dispose_engine, get_session_factory
from app.services.masking import refresh_global_masker

log = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging()
    log.info("app_start", env=settings.app_env)
    try:
        async with get_session_factory()() as db:
            await refresh_global_masker(db)
    except Exception as exc:  # noqa: BLE001 - startup must survive a cold database
        log.warning("masker_refresh_failed", error=str(exc))
    yield
    await dispose_engine()
    log.info("app_stop")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Xinqidian AI Operations Platform", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(health.router, prefix=settings.api_prefix)
    app.include_router(auth.router, prefix=settings.api_prefix)
    app.include_router(auth.me_router, prefix=settings.api_prefix)
    app.include_router(dashboard.router, prefix=settings.api_prefix)
    app.include_router(dashboard.my_router, prefix=settings.api_prefix)
    app.include_router(ingest.router, prefix=settings.api_prefix)
    app.include_router(knowledge.router, prefix=settings.api_prefix)
    app.include_router(chat.router, prefix=settings.api_prefix)
    app.include_router(chat.sessions_router, prefix=settings.api_prefix)
    app.include_router(chat.feedback_router, prefix=settings.api_prefix)
    app.include_router(agent.router, prefix=settings.api_prefix)
    app.include_router(approvals.router, prefix=settings.api_prefix)
    app.include_router(ops.router, prefix=settings.api_prefix)
    app.include_router(health.root_router)
    return app


app = create_app()
