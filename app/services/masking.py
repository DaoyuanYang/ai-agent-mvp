"""Build customer-name maskers from the database.

The mapping itself lives only in memory. API routers call :func:`build_masker`
at the serialisation boundary and pass the result down; agent turns build one
from their own database session. Updating the process-wide masker here also
keeps the structured logging processor in sync.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.masking import NameMasker, set_global_masker
from app.db.models.agent import Document, User
from app.db.models.biz import (
    Customer,
    CustomerAiQuota,
    CustomerAiQuotaSummary,
    CustomerAssignment,
    CustomerContact,
    CustomerProfile,
    CustomerQuotaEntitlement,
    CustomerServiceTicket,
)
from app.services.scope import visible_customer_ids


async def load_groups(db: AsyncSession) -> dict[str, tuple[str, ...]]:
    """Return canonical customer name -> extra textual variants.

    Names are not only taken from ``biz.customers``: assignments, quota
    snapshots and indexed documents can reference a customer that has since
    been removed from the customer table. Those names still need an alias so a
    response or log line cannot leak them.
    """

    rows = (
        await db.execute(
            select(Customer.customer_name, Customer.aliases).where(
                Customer.customer_name.is_not(None)
            )
        )
    ).all()
    groups: dict[str, tuple[str, ...]] = {}
    for name, aliases in rows:
        if not name:
            continue
        variants = tuple(
            alias for alias in (aliases or ()) if alias and alias != name
        )
        groups[name] = variants

    extra = union(
        select(CustomerAiQuota.customer_name.label("name")),
        select(CustomerAiQuotaSummary.customer_name.label("name")),
        select(CustomerAssignment.customer_name.label("name")),
        select(CustomerContact.customer_name.label("name")),
        select(CustomerProfile.customer_name.label("name")),
        select(CustomerQuotaEntitlement.customer_name.label("name")),
        select(CustomerServiceTicket.customer_name.label("name")),
    ).subquery()
    extra_names = (
        await db.execute(
            select(extra.c.name).where(extra.c.name.is_not(None), extra.c.name != "")
        )
    ).scalars().all()
    for name in extra_names:
        groups.setdefault(name, ())

    # A document may use a short spelling (e.g. an alias) for a customer that
    # is known by a longer canonical name. Attach it as a variant so both
    # spellings resolve to the same alias.
    document_rows = (
        await db.execute(
            select(Document.customer_name_raw, Customer.customer_name)
            .select_from(Document)
            .outerjoin(Customer, Document.customer_id == Customer.id)
            .where(Document.customer_name_raw.is_not(None), Document.customer_name_raw != "")
        )
    ).all()
    for raw_name, canonical in document_rows:
        if canonical:
            variants = list(groups.get(canonical, ()))
            if raw_name != canonical and raw_name not in variants:
                variants.append(raw_name)
            groups[canonical] = tuple(variants)
        else:
            groups.setdefault(raw_name, ())
    return groups


async def build_masker(
    db: AsyncSession, scope: set[uuid.UUID] | None
) -> NameMasker:
    """Build a scoped masker and refresh the logging masker.

    ``scope`` is the set of visible customer ids (``None`` means all). Visible
    names get the first aliases; every other customer still gets an alias so
    team/public knowledge snippets cannot leak real names.
    """

    groups = await load_groups(db)
    visible: list[str] | None = None
    if scope is not None:
        visible = [
            name
            for name, customer_id in (
                await db.execute(
                    select(Customer.customer_name, Customer.id).where(
                        Customer.id.in_(scope), Customer.customer_name.is_not(None)
                    )
                )
            ).all()
            if name
        ]
    masker = NameMasker.from_groups(groups, visible)
    set_global_masker(NameMasker.from_groups(groups))
    return masker


async def build_masker_for_user(db: AsyncSession, user: User) -> NameMasker:
    return await build_masker(db, await visible_customer_ids(db, user))


async def refresh_global_masker(db: AsyncSession) -> NameMasker:
    """Refresh the logging masker without building a scoped view."""

    masker = NameMasker.from_groups(await load_groups(db))
    set_global_masker(masker)
    return masker
