"""Dashboard read endpoints (P2 port of the legacy Miaoda dashboard).

Every endpoint is scoped: `admin`/`manager` see all customers, `member` sees
only customers listed in `biz.customer_assignments` for their identity.
Payload shapes follow the legacy dashboard contract.
"""

import uuid
from datetime import UTC

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user, get_customer_scope
from app.db.models.agent import User
from app.db.models.biz import Customer
from app.db.session import get_db
from app.services import dashboard as service

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
my_router = APIRouter(tags=["dashboard"])


def _split_csv(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for value in values or []:
        out.extend(part.strip() for part in value.split(",") if part.strip())
    return out


async def _ensure_visible(
    db: AsyncSession, scope: set[uuid.UUID] | None, name: str
) -> None:
    customer_id = (
        await db.execute(select(Customer.id).where(Customer.customer_name == name))
    ).scalar_one_or_none()
    # Unknown and unauthorized names look identical on purpose.
    if customer_id is None or (scope is not None and customer_id not in scope):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "customer_not_found")


@router.get("/customers")
async def list_customers(
    industries_l1: list[str] | None = Query(None),
    industries_l2: list[str] | None = Query(None),
    search: str | None = Query(None),
    scope: set[uuid.UUID] | None = Depends(get_customer_scope),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await service.list_customers(
        db,
        scope,
        industries_l1=_split_csv(industries_l1),
        industries_l2=_split_csv(industries_l2),
        search=search,
    )


@router.get("/overview")
async def overview(
    date_from: str | None = Query(None, alias="from"),
    date_to: str | None = Query(None, alias="to"),
    scope: set[uuid.UUID] | None = Depends(get_customer_scope),
    db: AsyncSession = Depends(get_db),
) -> dict:
    start, end = service.parse_range(date_from, date_to)
    return await service.aggregate_dashboard(db, scope, start, end)


@router.get("/compare")
async def compare(
    names: list[str] | None = Query(None),
    date_from: str | None = Query(None, alias="from"),
    date_to: str | None = Query(None, alias="to"),
    scope: set[uuid.UUID] | None = Depends(get_customer_scope),
    db: AsyncSession = Depends(get_db),
) -> dict:
    unique = list(dict.fromkeys(_split_csv(names)))[:5]
    start, end = service.parse_range(date_from, date_to)
    return await service.compare_customers(db, scope, unique, start, end)


@router.get("/customers/{name}")
async def customer_dashboard(
    name: str,
    date_from: str | None = Query(None, alias="from"),
    date_to: str | None = Query(None, alias="to"),
    scope: set[uuid.UUID] | None = Depends(get_customer_scope),
    db: AsyncSession = Depends(get_db),
) -> dict:
    await _ensure_visible(db, scope, name)
    start, end = service.parse_range(date_from, date_to)
    data = await service.customer_dashboard(db, name, start, end)
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "customer_not_found")
    return data


@router.get("/customers/{name}/quota-summary")
async def customer_quota_summary(
    name: str,
    scope: set[uuid.UUID] | None = Depends(get_customer_scope),
    db: AsyncSession = Depends(get_db),
) -> dict:
    await _ensure_visible(db, scope, name)
    from datetime import datetime

    return {
        "data": await service.quota_summary(db, name),
        "syncedAt": datetime.now(UTC).isoformat(),
    }


@my_router.get("/my-customers")
async def my_customers(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    return await service.my_customers(db, user)
