"""In-process stop registry for running agent turns.

Single-process MVP: an asyncio.Event per run makes stop take effect within a
token tick. The Redis key is best-effort redundancy for a future multi-worker
deployment. The runtime seam in ``app/agent/runtime.py`` delegates its ``stop``
method here; this module stays engine-agnostic.
"""

from __future__ import annotations

import asyncio
import uuid

import structlog

log = structlog.get_logger(__name__)

_cancels: dict[str, asyncio.Event] = {}


def register(run_id: uuid.UUID | str) -> asyncio.Event:
    event = asyncio.Event()
    _cancels[str(run_id)] = event
    return event


def request_stop(run_id: uuid.UUID | str) -> bool:
    event = _cancels.get(str(run_id))
    if event is None:
        return False
    event.set()
    return True


def clear(run_id: uuid.UUID | str) -> None:
    _cancels.pop(str(run_id), None)


async def mark_redis_stop(run_id: uuid.UUID | str) -> None:
    try:
        import redis.asyncio as redis

        from app.core.config import get_settings

        client = redis.from_url(get_settings().redis_url, socket_connect_timeout=1, socket_timeout=1)
        try:
            await client.set(f"xq:stop:{run_id}", "1", ex=60)
        finally:
            await client.aclose()
    except Exception as exc:  # noqa: BLE001 - redundancy only
        log.debug("redis_stop_mark_failed", error=str(exc))
