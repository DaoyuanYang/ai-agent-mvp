"""Approval inbox and decisions (report sending v1)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user
from app.db.models.agent import User
from app.db.session import get_db
from app.services import approvals as service
from app.services.masking import build_masker_for_user

router = APIRouter(prefix="/approvals", tags=["approvals"])


class Decision(BaseModel):
    decision: str = Field(pattern="^(approved|rejected)$")
    comment: str | None = Field(default=None, max_length=1000)


@router.get("")
async def list_approvals(
    status_filter: str | None = Query(None, alias="status"),
    limit: int = Query(50, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    rows = await service.list_approvals(db, status=status_filter, limit=limit)
    if user.role not in {"admin", "manager"}:
        rows = [row for row in rows if row["requestedBy"] == str(user.id)]
    masker = await build_masker_for_user(db, user)
    return {"approvals": masker.mask_value(rows)}


@router.get("/{approval_id}")
async def get_approval(
    approval_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    approval = await service.get_approval(db, approval_id)
    if approval is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "approval_not_found")
    if user.role not in {"admin", "manager"} and approval.requested_by != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "approval_not_found")
    masker = await build_masker_for_user(db, user)
    return masker.mask_value(service._payload(approval))


@router.post("/{approval_id}/decide")
async def decide(
    approval_id: uuid.UUID,
    body: Decision,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    if user.role not in {"admin", "manager"}:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "insufficient role")
    approval = await service.get_approval(db, approval_id)
    if approval is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "approval_not_found")
    masker = await build_masker_for_user(db, user)
    try:
        result = await service.decide(
            db,
            approval=approval,
            user=user,
            decision=body.decision,
            comment=body.comment,
            masker=masker,
        )
        return masker.mask_value(result)
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    except ValueError as exc:
        if str(exc) == "approval_not_pending":
            raise HTTPException(status.HTTP_409_CONFLICT, "approval_not_pending") from exc
        if str(exc) == "approval_expired":
            raise HTTPException(status.HTTP_410_GONE, "approval_expired") from exc
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
