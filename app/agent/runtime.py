"""Pluggable agent runtime boundary.

A chat turn is produced by an :class:`AgentRuntime`. The default ``native``
runtime is the existing in-process ``app.agent.graph.run_turn`` generator, so
selecting it keeps the SSE frames, persistence and stop semantics exactly as
they were. The seam lets a different engine be selected with ``AGENT_RUNTIME``
and reported through ``GET /api/agent/runtime`` without touching the chat
endpoint.

Phase 1 ships only the native runtime. See ``docs/adr/0002-agent-runtime.md``
for why an embedded DeepSeek Harness sidecar is not part of this change.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from typing import Any, Protocol, runtime_checkable

import structlog

from app.agent.cancellation import request_stop
from app.agent.graph import TurnContext, run_turn
from app.core.config import get_settings

log = structlog.get_logger(__name__)

AgentEvent = tuple[str, dict[str, Any]]
DEFAULT_RUNTIME = "native"


@dataclass(frozen=True)
class RuntimeCapabilities:
    """What a runtime promises the chat surface."""

    streaming: bool = True
    citations: bool = True
    charts: bool = True
    approval: bool = True
    usage: bool = True
    stop: bool = True
    disconnect_persisted: bool = True

    def as_dict(self) -> dict[str, bool]:
        return asdict(self)


@runtime_checkable
class AgentRuntime(Protocol):
    name: str
    capabilities: RuntimeCapabilities

    def run(self, ctx: TurnContext) -> AsyncIterator[AgentEvent]:
        """Yield ``(sse_event, payload)`` pairs for one turn."""
        ...

    async def stop(self, run_id: uuid.UUID | str) -> bool:
        """Request cancellation; return ``False`` when the run is unknown."""
        ...


class NativeRuntime:
    """The existing in-process graph, unchanged behind the protocol."""

    name = "native"
    capabilities = RuntimeCapabilities()

    async def run(self, ctx: TurnContext) -> AsyncIterator[AgentEvent]:
        async for event, data in run_turn(ctx):
            yield event, data

    async def stop(self, run_id: uuid.UUID | str) -> bool:
        return request_stop(run_id)


_RUNTIMES: dict[str, AgentRuntime] = {NativeRuntime.name: NativeRuntime()}


def _requested_name(name: str | None = None) -> str:
    return (name or get_settings().agent_runtime or DEFAULT_RUNTIME).strip().lower()


def get_runtime(name: str | None = None) -> AgentRuntime:
    """Resolve a runtime, falling back to native for an unknown name.

    The fallback is logged and surfaced by :func:`runtime_status` so a typo is
    visible instead of silently changing behavior beyond the documented default.
    """
    requested = _requested_name(name)
    runtime = _RUNTIMES.get(requested)
    if runtime is None:
        log.warning("agent_runtime_unknown", requested=requested, fallback=DEFAULT_RUNTIME)
        return _RUNTIMES[DEFAULT_RUNTIME]
    return runtime


def runtime_status(name: str | None = None) -> dict[str, Any]:
    """Describe the requested and effective runtime for the status endpoint."""
    requested = _requested_name(name)
    runtime = _RUNTIMES.get(requested) or _RUNTIMES[DEFAULT_RUNTIME]
    return {
        "runtime": runtime.name,
        "requested": requested,
        "default": DEFAULT_RUNTIME,
        "available": requested in _RUNTIMES,
        "supported": sorted(_RUNTIMES),
        "capabilities": runtime.capabilities.as_dict(),
    }
