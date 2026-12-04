"""Row-level customer visibility derived from biz.customer_assignments.

admin/manager see everything (returns None). Members see only customers where
their Feishu open_id or display name appears in any assignment role.
"""

import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent import User
from app.db.models.biz import CustomerAssignment

FULL_ACCESS_ROLES = {"admin", "manager"}


async def visible_customer_ids(db: AsyncSession, user: User) -> set[uuid.UUID] | None:
    if user.role in FULL_ACCESS_ROLES:
        return None
    stmt = select(CustomerAssignment.customer_id).where(
        CustomerAssignment.customer_id.is_not(None),
        or_(
            CustomerAssignment.fde_open_id == user.feishu_open_id,
            CustomerAssignment.fde_b_open_id == user.feishu_open_id,
            CustomerAssignment.fde_name == user.name,
            CustomerAssignment.csm_name == user.name,
            CustomerAssignment.rm_name == user.name,
        ),
    )
    rows = (await db.execute(stmt)).scalars().all()
    return {r for r in rows if r}


def is_allowed(scope: set[uuid.UUID] | None, customer_id: uuid.UUID) -> bool:
    return scope is None or customer_id in scope
