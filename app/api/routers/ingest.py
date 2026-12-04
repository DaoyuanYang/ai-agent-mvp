"""Ingest write endpoints for dashboard business data (C360 scraper contract).

Auth is a shared bearer token (`INGEST_TOKEN`), matching the legacy contract.
When the token is unset the endpoint is open in dev/test and refuses to serve
in production.
"""

import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import get_db
from app.services import ingest as service

router = APIRouter(prefix="/ingest", tags=["ingest"])


async def require_ingest_auth(authorization: str | None = Header(default=None)) -> None:
    settings = get_settings()
    if not settings.ingest_token:
        if settings.is_production:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "ingest token not configured"
            )
        return
    expected = f"Bearer {settings.ingest_token}"
    if not authorization or not secrets.compare_digest(authorization, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid ingest token")


def _records(payload: dict) -> list:
    records = payload.get("records") if isinstance(payload, dict) else None
    if not isinstance(records, list):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "body.records 必须是数组")
    return records


@router.post("/quota", dependencies=[Depends(require_ingest_auth)])
async def ingest_quota(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    _records(payload)
    return await service.ingest_quota(db, payload)


@router.post("/quota-summary", dependencies=[Depends(require_ingest_auth)])
async def ingest_quota_summary(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    _records(payload)
    return await service.ingest_quota_summary(db, payload)


@router.post("/assignments", dependencies=[Depends(require_ingest_auth)])
async def ingest_assignments(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    _records(payload)
    return await service.ingest_assignments(db, payload)
