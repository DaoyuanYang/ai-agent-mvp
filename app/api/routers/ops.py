"""Ops endpoints (run volume, quality signals, cost)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import require_roles
from app.db.models.agent import User
from app.db.session import get_db
from app.services import ops

router = APIRouter(prefix="/ops", tags=["ops"])


@router.get("/summary")
async def summary(
    days: int = Query(7, ge=1, le=90),
    _: User = Depends(require_roles("admin", "manager")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await ops.summary(db, days)


@router.get("/quality")
async def quality(
    days: int = Query(30, ge=1, le=365),
    _: User = Depends(require_roles("admin", "manager")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await ops.quality(db, days)


@router.get("/costs")
async def costs(
    days: int = Query(30, ge=1, le=365),
    _: User = Depends(require_roles("admin", "manager")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await ops.costs(db, days)
