"""Async engine/session management plus lightweight component probes."""

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_readonly_engine: AsyncEngine | None = None
_readonly_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            settings.database_url,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_pre_ping=True,
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _session_factory


async def get_db() -> AsyncIterator[AsyncSession]:
    async with get_session_factory()() as session:
        yield session


def get_readonly_session_factory() -> async_sessionmaker[AsyncSession]:
    """Read-only role for the SQL tool; falls back to the app engine locally."""
    global _readonly_engine, _readonly_session_factory
    settings = get_settings()
    if not settings.database_readonly_url:
        return get_session_factory()
    if _readonly_session_factory is None:
        _readonly_engine = create_async_engine(
            settings.database_readonly_url, pool_size=2, pool_pre_ping=True
        )
        _readonly_session_factory = async_sessionmaker(
            _readonly_engine, expire_on_commit=False
        )
    return _readonly_session_factory


async def check_db() -> dict:
    """Return {'ok': bool, 'detail': str} for the database."""
    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"ok": True, "detail": "connected"}
    except Exception as exc:  # noqa: BLE001 - health probes must not raise
        return {"ok": False, "detail": type(exc).__name__}


async def check_redis() -> dict:
    settings = get_settings()
    try:
        import redis.asyncio as redis

        client = redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1)
        try:
            await client.ping()
        finally:
            await client.aclose()
        return {"ok": True, "detail": "connected"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": type(exc).__name__}


async def dispose_engine() -> None:
    global _engine, _session_factory, _readonly_engine, _readonly_session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
    if _readonly_engine is not None:
        await _readonly_engine.dispose()
        _readonly_engine = None
        _readonly_session_factory = None
