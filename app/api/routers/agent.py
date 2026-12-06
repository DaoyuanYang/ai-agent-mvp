"""Read-only agent runtime introspection."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.agent.runtime import runtime_status
from app.auth.deps import get_current_user
from app.db.models.agent import User

router = APIRouter(prefix="/agent", tags=["agent"])


@router.get("/runtime")
async def get_agent_runtime(_user: User = Depends(get_current_user)) -> dict:
    """Return the selected runtime, whether it is available, and its capabilities."""
    return runtime_status()
