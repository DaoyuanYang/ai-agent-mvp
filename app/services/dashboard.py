"""Dashboard read models ported from the legacy Miaoda dashboard.

Payload shapes intentionally mirror `customer-ai-dashboard` so the React app
can reuse the same chart wiring and the numbers stay directly comparable.
Two legacy quirks are preserved on purpose:

- Only the 12 `SERIES` products appear in charts; `feishu_project_ai` is
  stored but excluded from series and from `kpi.totalAll` (legacy did the
  same because it was added to the table after the chart was built).
- `syncedAt` / `dataMaxDate` always reflect the whole table (not the current
  date range), so "last N days" shortcuts anchor to the true data edge.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on as postgresql_distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent import User
from app.db.models.biz import (
    Customer,
    CustomerAiQuota,
    CustomerAiQuotaSummary,
    CustomerAssignment,
    CustomerProfile,
)

# (column attribute, display name) in legacy PRODUCT_FIELDS order.
SERIES: tuple[tuple[str, str], ...] = (
    ("doc_ai_summary", "文档 AI 速览"),
    ("feishu_apaas", "飞书 aPaaS"),
    ("miaoda", "妙搭"),
    ("aily_agent", "飞书 aily 智能体"),
    ("knowledge_qa", "知识问答"),
    ("feishu_openclaw", "飞书 OpenClaw"),
    ("smart_minutes", "智能纪要"),
    ("aily_dedicated", "飞书 aily 专用额度"),
    ("aily_app", "飞书 aily 应用"),
    ("aily_companion", "飞书 aily 智能伙伴"),
    ("bitable_ai", "多维表格 AI"),
    ("aily_pro", "飞书 aily 专业版"),
)

PRODUCT_PALETTE = (
    "#5B8FF9", "#5AD8A6", "#5D7092", "#F6BD16", "#E8684A",
    "#6DC8EC", "#9270CA", "#FF9D4D", "#269A99", "#FF99C3",
    "#A1A0F8",
)

AGGREGATE_NAME = "📊 全部客户合计"

# Roles used by the assignments table, in the legacy display order.
ASSIGNMENT_ROLES = ("FDE", "FDE-B角", "CSM", "RM")


def parse_range(date_from: str | None, date_to: str | None) -> tuple[date | None, date | None]:
    """Normalize from/to query params; invalid values are dropped, reversed swapped."""

    def parse(value: str | None) -> date | None:
        if not value:
            return None
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None

    start, end = parse(date_from), parse(date_to)
    if start and end and start > end:
        start, end = end, start
    return start, end


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _apply_range(stmt, start: date | None, end: date | None):
    if start:
        stmt = stmt.where(CustomerAiQuota.record_date >= start)
    if end:
        stmt = stmt.where(CustomerAiQuota.record_date <= end)
    return stmt


async def freshness(db: AsyncSession) -> dict[str, str | None]:
    """Whole-table scalars: MAX(synced_at), MAX(record_date)."""
    row = (
        await db.execute(
            select(
                func.max(CustomerAiQuota.synced_at),
                func.max(CustomerAiQuota.record_date),
            )
        )
    ).one()
    synced_at, max_date = row
    return {
        "syncedAt": synced_at.isoformat() if synced_at else None,
        "dataMaxDate": max_date.isoformat() if max_date else None,
    }


async def list_customers(
    db: AsyncSession,
    scope: set[uuid.UUID] | None,
    *,
    industries_l1: list[str] | None = None,
    industries_l2: list[str] | None = None,
    search: str | None = None,
) -> dict:
    profile = (
        select(
            CustomerProfile.customer_name,
            CustomerProfile.industry_l1,
            CustomerProfile.industry_l2,
        )
        .order_by(CustomerProfile.customer_name, CustomerProfile.synced_at.desc().nulls_last())
        .ext(postgresql_distinct_on(CustomerProfile.customer_name))
        .subquery()
    )

    stmt = (
        select(
            Customer.customer_name,
            Customer.aliases,
            profile.c.industry_l1,
            profile.c.industry_l2,
        )
        .select_from(Customer)
        .outerjoin(profile, profile.c.customer_name == Customer.customer_name)
        .where(Customer.customer_name.is_not(None), Customer.customer_name != "")
    )
    if scope is not None:
        stmt = stmt.where(Customer.id.in_(scope))
    if industries_l1:
        stmt = stmt.where(profile.c.industry_l1.in_(industries_l1))
    if industries_l2:
        stmt = stmt.where(profile.c.industry_l2.in_(industries_l2))
    if search and search.strip():
        pattern = f"%{_escape_like(search.strip())}%"
        stmt = stmt.where(
            or_(
                Customer.customer_name.ilike(pattern, escape="\\"),
                func.array_to_string(Customer.aliases, "\n").ilike(pattern, escape="\\"),
            )
        )
    stmt = stmt.order_by(Customer.customer_name)

    rows = (await db.execute(stmt)).all()
    customers = [
        {
            "id": row.customer_name,
            "name": row.customer_name,
            "industries": {"l1": row.industry_l1, "l2": row.industry_l2},
            "aliases": list(row.aliases or []),
        }
        for row in rows
        if row.customer_name
    ]

    l1 = (
        await db.execute(
            select(CustomerProfile.industry_l1)
            .where(CustomerProfile.industry_l1.is_not(None), CustomerProfile.industry_l1 != "")
            .distinct()
            .order_by(CustomerProfile.industry_l1)
        )
    ).scalars().all()
    l2 = (
        await db.execute(
            select(CustomerProfile.industry_l2)
            .where(CustomerProfile.industry_l2.is_not(None), CustomerProfile.industry_l2 != "")
            .distinct()
            .order_by(CustomerProfile.industry_l2)
        )
    ).scalars().all()
    return {"customers": customers, "industries": {"l1": list(l1), "l2": list(l2)}}


def _build_dashboard(name: str, rows: list) -> dict:
    dates = [row.record_date.isoformat() for row in rows]

    stats = []
    for index, (column, label) in enumerate(SERIES):
        data = [int(getattr(row, column) or 0) for row in rows]
        stats.append(
            {
                "name": label,
                "data": data,
                "total": sum(data),
                "color": PRODUCT_PALETTE[index % len(PRODUCT_PALETTE)],
            }
        )
    stats.sort(key=lambda item: item["total"], reverse=True)

    total_all = sum(item["total"] for item in stats)
    days = len(dates)
    avg_daily = round(total_all / days) if days else 0
    product_count = sum(1 for item in stats if item["total"] > 0)

    daily_totals = [sum(item["data"][i] for item in stats) for i in range(days)]
    peak_idx = 0
    for i, value in enumerate(daily_totals):
        if value > daily_totals[peak_idx]:
            peak_idx = i

    return {
        "customer": {"id": name, "name": name},
        "dates": dates,
        "series": stats,
        "kpi": {
            "totalAll": total_all,
            "avgDaily": avg_daily,
            "days": days,
            "productCount": product_count,
        },
        "peakDay": {
            "date": dates[peak_idx] if dates else "-",
            "total": daily_totals[peak_idx] if daily_totals else 0,
        },
        "topProducts": [
            {
                "name": item["name"],
                "total": item["total"],
                "ratio": round(item["total"] / total_all * 100, 2) if total_all > 0 else 0,
            }
            for item in stats
        ],
        "syncedAt": None,
        "dataMaxDate": None,
    }


async def customer_dashboard(
    db: AsyncSession, name: str, start: date | None, end: date | None
) -> dict | None:
    columns = [CustomerAiQuota.record_date] + [
        getattr(CustomerAiQuota, column) for column, _ in SERIES
    ]
    stmt = select(*columns).where(CustomerAiQuota.customer_name == name)
    stmt = _apply_range(stmt, start, end).order_by(CustomerAiQuota.record_date)
    rows = (await db.execute(stmt)).all()

    if not rows and not (start or end):
        return None
    data = _build_dashboard(name, rows)
    data.update(await freshness(db))
    return data


async def aggregate_dashboard(
    db: AsyncSession,
    scope: set[uuid.UUID] | None,
    start: date | None,
    end: date | None,
) -> dict:
    sums = [
        func.coalesce(func.sum(getattr(CustomerAiQuota, column)), 0).label(column)
        for column, _ in SERIES
    ]
    stmt = select(CustomerAiQuota.record_date, *sums)
    if scope is not None:
        stmt = stmt.where(CustomerAiQuota.customer_id.in_(scope))
    stmt = _apply_range(stmt, start, end)
    stmt = stmt.group_by(CustomerAiQuota.record_date).order_by(CustomerAiQuota.record_date)
    rows = (await db.execute(stmt)).all()

    data = _build_dashboard(AGGREGATE_NAME, rows)
    data.update(await freshness(db))
    return data


async def compare_customers(
    db: AsyncSession,
    scope: set[uuid.UUID] | None,
    names: list[str],
    start: date | None,
    end: date | None,
) -> dict:
    if not names:
        return {"customers": [], **await freshness(db)}

    allowed = names
    if scope is not None:
        visible = set(
            (
                await db.execute(
                    select(Customer.customer_name).where(
                        Customer.customer_name.in_(names), Customer.id.in_(scope)
                    )
                )
            ).scalars().all()
        )
        allowed = [name for name in names if name in visible]

    by_name: dict[str, dict[str, list]] = {name: {"dates": [], "daily": []} for name in names}
    if allowed:
        stmt = (
            select(
                CustomerAiQuota.customer_name,
                CustomerAiQuota.record_date,
                func.sum(CustomerAiQuota.total).label("daily_total"),
            )
            .where(CustomerAiQuota.customer_name.in_(allowed))
            .group_by(CustomerAiQuota.customer_name, CustomerAiQuota.record_date)
            .order_by(CustomerAiQuota.customer_name, CustomerAiQuota.record_date)
        )
        stmt = _apply_range(stmt, start, end)
        for row in (await db.execute(stmt)).all():
            group = by_name.setdefault(
                row.customer_name, {"dates": [], "daily": []}
            )
            group["dates"].append(row.record_date.isoformat())
            group["daily"].append(int(row.daily_total or 0))

    customers = []
    for name in names:
        group = by_name[name]
        total_all = sum(group["daily"])
        days = len(group["dates"])
        customers.append(
            {
                "name": name,
                "dates": group["dates"],
                "daily": group["daily"],
                "kpi": {
                    "totalAll": total_all,
                    "avgDaily": round(total_all / days) if days else 0,
                    "days": days,
                },
            }
        )
    return {"customers": customers, **await freshness(db)}


def _decimal_text(value: Decimal | float | None) -> str | None:
    if value is None:
        return None
    text = format(Decimal(str(value)).normalize(), "f")
    return text


def _metric(row: CustomerAiQuotaSummary, prefix: str) -> dict | None:
    total = getattr(row, f"{prefix}_total_quota")
    start = getattr(row, f"{prefix}_service_start_date")
    end = getattr(row, f"{prefix}_service_end_date")
    time_progress = getattr(row, f"{prefix}_time_progress")
    forecast_progress = getattr(row, f"{prefix}_forecast_progress")
    quota_days = getattr(row, f"{prefix}_quota_remaining_days", None)
    actual_days = getattr(row, f"{prefix}_actual_remaining_days", None)

    if all(
        v is None
        for v in (total, start, end, time_progress, forecast_progress, quota_days, actual_days)
    ):
        return None

    time_progress = float(time_progress) if time_progress is not None else None
    forecast_progress = float(forecast_progress) if forecast_progress is not None else None
    current = (
        forecast_progress * time_progress / 100
        if forecast_progress is not None and time_progress is not None
        else None
    )
    return {
        "totalQuota": _decimal_text(total),
        "serviceStartDate": start.isoformat() if start else None,
        "serviceEndDate": end.isoformat() if end else None,
        "timeProgress": time_progress,
        "forecastProgress": forecast_progress,
        "currentProgress": current,
        "quotaRemainingDays": quota_days,
        "actualRemainingDays": actual_days,
    }


def _burn_rate(metric: dict | None) -> float | None:
    if not metric:
        return None
    time_progress, forecast = metric["timeProgress"], metric["forecastProgress"]
    if time_progress is None or forecast is None or time_progress <= 0:
        return None
    return forecast / time_progress


async def quota_summary(db: AsyncSession, name: str) -> dict | None:
    row = (
        await db.execute(
            select(CustomerAiQuotaSummary)
            .where(CustomerAiQuotaSummary.customer_name == name)
            .order_by(
                CustomerAiQuotaSummary.scrape_time.desc().nulls_last(),
                CustomerAiQuotaSummary.synced_at.desc().nulls_last(),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None

    ai_general = _metric(row, "ai_general")
    aily_special = _metric(row, "aily_special")
    forecasts = [
        m["forecastProgress"] for m in (ai_general, aily_special) if m and m["forecastProgress"] is not None
    ]
    burn_rates = [b for b in (_burn_rate(ai_general), _burn_rate(aily_special)) if b is not None]
    return {
        "customerName": name,
        "scrapeTime": row.scrape_time.isoformat() if row.scrape_time else None,
        "scrapeBatch": row.scrape_batch,
        "dataSource": row.data_source,
        "aiGeneral": ai_general,
        "ailySpecial": aily_special,
        "maxForecastProgress": max(forecasts) if forecasts else None,
        "maxBurnRate": max(burn_rates) if burn_rates else None,
    }


def _quota_lite(ai_general: dict | None, aily_special: dict | None) -> dict | None:
    candidates = [
        ("ai_general", ai_general),
        ("aily_special", aily_special),
    ]
    scored = []
    for key, metric in candidates:
        forecast = metric["forecastProgress"] if metric else None
        burn = _burn_rate(metric)
        if forecast is None and burn is None:
            continue
        scored.append((key, forecast, burn))
    if not scored:
        return None
    # Mirror legacy ordering: forecast desc first, burn rate as tiebreak.
    scored.sort(
        key=lambda item: (
            item[1] is not None,
            item[1] if item[1] is not None else float("-inf"),
            item[2] if item[2] is not None else float("-inf"),
        ),
        reverse=True,
    )
    worst_key, forecast, burn = scored[0]

    severity = None
    if forecast is not None:
        severity = (
            "destructive" if forecast >= 100
            else "warning" if forecast >= 80
            else "info" if forecast >= 50
            else "success"
        )
    elif burn is not None:
        severity = (
            "destructive" if burn >= 1.5
            else "warning" if burn >= 1.2
            else "info" if burn >= 1.0
            else "success"
        )
    return {
        "worstMetric": worst_key,
        "forecastProgress": forecast,
        "burnRate": burn,
        "severity": severity,
    }


async def my_customers(db: AsyncSession, user: User) -> list[dict]:
    """Customers where the user holds any assignment role (owner view)."""
    stmt = select(CustomerAssignment).where(
        or_(
            CustomerAssignment.fde_open_id == user.feishu_open_id,
            CustomerAssignment.fde_b_open_id == user.feishu_open_id,
            CustomerAssignment.fde_name == user.name,
            CustomerAssignment.csm_name == user.name,
            CustomerAssignment.rm_name == user.name,
        )
    )
    assignments = (await db.execute(stmt)).scalars().all()
    if not assignments:
        return []

    names = [a.customer_name for a in assignments]

    profiles = (
        await db.execute(
            select(
                CustomerProfile.customer_name,
                CustomerProfile.industry_l1,
                CustomerProfile.industry_l2,
            )
            .where(CustomerProfile.customer_name.in_(names))
            .ext(postgresql_distinct_on(CustomerProfile.customer_name))
            .order_by(CustomerProfile.customer_name, CustomerProfile.synced_at.desc().nulls_last())
        )
    ).all()
    industries = {
        row.customer_name: {"l1": row.industry_l1, "l2": row.industry_l2} for row in profiles
    }

    summaries = (
        await db.execute(
            select(CustomerAiQuotaSummary)
            .where(CustomerAiQuotaSummary.customer_name.in_(names))
            .ext(postgresql_distinct_on(CustomerAiQuotaSummary.customer_name))
            .order_by(
                CustomerAiQuotaSummary.customer_name,
                CustomerAiQuotaSummary.scrape_time.desc().nulls_last(),
                CustomerAiQuotaSummary.synced_at.desc().nulls_last(),
            )
        )
    ).scalars().all()
    lite = {
        row.customer_name: _quota_lite(
            _metric(row, "ai_general"), _metric(row, "aily_special")
        )
        for row in summaries
    }

    out = []
    for assignment in assignments:
        is_fde = assignment.fde_name == user.name or (
            assignment.fde_open_id and assignment.fde_open_id == user.feishu_open_id
        )
        is_fde_b = assignment.fde_b_name == user.name or (
            assignment.fde_b_open_id and assignment.fde_b_open_id == user.feishu_open_id
        )
        is_csm = assignment.csm_name == user.name
        is_rm = assignment.rm_name == user.name
        my_roles = [
            role
            for role, matched in (
                ("FDE", is_fde),
                ("FDE-B角", is_fde_b),
                ("CSM", is_csm),
                ("RM", is_rm),
            )
            if matched
        ]
        out.append(
            {
                "customerId": str(assignment.customer_id) if assignment.customer_id else assignment.customer_name,
                "customerName": assignment.customer_name,
                "roles": {
                    "FDE": {"openId": assignment.fde_open_id, "name": assignment.fde_name}
                    if assignment.fde_name
                    else None,
                    "FDE-B角": {
                        "openId": assignment.fde_b_open_id,
                        "name": assignment.fde_b_name,
                    }
                    if assignment.fde_b_name
                    else None,
                    "CSM": {"name": assignment.csm_name} if assignment.csm_name else None,
                    "RM": {"name": assignment.rm_name} if assignment.rm_name else None,
                },
                "myRoles": my_roles,
                "syncedAt": assignment.synced_at.isoformat() if assignment.synced_at else None,
                "industries": industries.get(assignment.customer_name),
                "quotaSummary": lite.get(assignment.customer_name),
            }
        )
    return out
