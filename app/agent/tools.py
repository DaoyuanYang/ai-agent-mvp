"""Curated agent tools. Every tool enforces the caller's customer scope.

Each returns a JSON-safe dict that is both fed to the LLM and persisted in
`agent.run_steps`. Numbers are computed in SQL with the same口径 as the
dashboard (`SERIES` columns, data-edge anchor), never by the model.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import distinct_on as pg_distinct_on
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics import opportunity, portfolio
from app.analytics.forecast import SeriesPoint, forecast
from app.analytics.sql_guard import MAX_ROWS, TIMEOUT_MS, SQLGuardError
from app.analytics.sql_guard import validate as validate_sql
from app.db.models.agent import Document, User
from app.db.models.biz import (
    Customer,
    CustomerAiQuota,
    CustomerAiQuotaSummary,
    CustomerAssignment,
    CustomerContact,
    CustomerProfile,
    CustomerServiceTicket,
)
from app.rag.retriever import hybrid_search
from app.services.dashboard import SERIES, _burn_rate, _metric, freshness

PRODUCT_COLUMN = {label: column for column, label in SERIES}
USAGE_COLUMNS = [getattr(CustomerAiQuota, column) for column, _ in SERIES]


def series_total_expr():
    """Per-row total across the 12 dashboard series columns."""
    return sum(func.coalesce(column, 0) for column in USAGE_COLUMNS)


def series_total_sum():
    """SQL aggregate of the per-row series total across rows."""
    return func.sum(series_total_expr())


async def get_anchor(db: AsyncSession) -> date:
    info = await freshness(db)
    raw = info.get("dataMaxDate")
    return date.fromisoformat(raw) if raw else date.today()


def _scope_filter(stmt, scope: set[uuid.UUID] | None):
    if scope is not None:
        return stmt.where(CustomerAiQuota.customer_id.in_(scope))
    return stmt


async def _assert_visible(db: AsyncSession, scope: set[uuid.UUID] | None, name: str) -> None:
    row = (
        await db.execute(select(Customer.id).where(Customer.customer_name == name))
    ).scalar_one_or_none()
    if row is None or (scope is not None and row not in scope):
        raise PermissionError(f"客户「{name}」不在你的可见范围内")


def _bucket(points: list[tuple[date, int]], max_points: int = 45) -> list[dict]:
    """Downsample long ranges to weekly buckets so prompts stay small."""
    if len(points) <= max_points:
        return [{"date": day.isoformat(), "value": value} for day, value in points]
    buckets: dict[date, int] = {}
    for day, value in points:
        week = day - timedelta(days=day.weekday())
        buckets[week] = buckets.get(week, 0) + value
    return [
        {"week": week.isoformat(), "value": value} for week, value in sorted(buckets.items())
    ]


def _chart_option(title: str, points: list[dict], *, unit: str = "用量") -> dict:
    x = [point.get("date") or point.get("week") for point in points]
    y = [point["value"] for point in points]
    return {
        "title": {"text": title, "textStyle": {"fontSize": 13}},
        "tooltip": {"trigger": "axis"},
        "grid": {"left": 48, "right": 16, "top": 36, "bottom": 28},
        "xAxis": {"type": "category", "data": x, "axisLabel": {"hideOverlap": True}},
        "yAxis": {"type": "value", "name": unit},
        "series": [
            {
                "name": title,
                "type": "line",
                "smooth": True,
                "showSymbol": False,
                "areaStyle": {"opacity": 0.12},
                "data": y,
            }
        ],
    }


async def tool_rag_search(
    db: AsyncSession,
    question: str,
    scope: set[uuid.UUID] | None,
    *,
    customer: str | None = None,
    limit: int = 6,
) -> dict:
    hits = await hybrid_search(db, question, scope=scope, limit=limit, use_rerank=False)
    if customer:
        hits = [hit for hit in hits if (hit.customer or "").startswith(customer)] or hits
    results = [
        {
            "title": hit.title,
            "section": hit.section,
            "customer": hit.customer,
            "snippet": hit.content[:400],
            "sourceKey": hit.source_key,
            "url": hit.url,
            "score": hit.score,
        }
        for hit in hits
    ]
    return {
        "tool": "rag_search",
        "query": question,
        "results": results,
        "citations": [hit.citation() for hit in hits],
    }


async def tool_customer_360(
    db: AsyncSession, name: str, scope: set[uuid.UUID] | None, anchor: date
) -> dict:
    await _assert_visible(db, scope, name)
    profile = (
        await db.execute(
            select(CustomerProfile)
            .where(CustomerProfile.customer_name == name)
            .order_by(CustomerProfile.synced_at.desc().nulls_last())
            .limit(1)
        )
    ).scalar_one_or_none()
    assignment = (
        await db.execute(
            select(CustomerAssignment)
            .where(CustomerAssignment.customer_name == name)
            .order_by(CustomerAssignment.synced_at.desc().nulls_last())
            .limit(1)
        )
    ).scalar_one_or_none()

    start = anchor - timedelta(days=89)
    usage = (
        await db.execute(
            select(series_total_sum().label("total"), func.count().label("days"))
            .where(
                CustomerAiQuota.customer_name == name,
                CustomerAiQuota.record_date >= start,
                CustomerAiQuota.record_date <= anchor,
            )
        )
    ).one()

    summary_row = (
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
    ai_general = _metric(summary_row, "ai_general") if summary_row else None
    aily_special = _metric(summary_row, "aily_special") if summary_row else None

    contacts = (
        await db.execute(
            select(
                func.count().label("total"),
                func.count().filter(CustomerContact.kdm.is_(True)).label("kdm"),
            ).where(CustomerContact.customer_name == name)
        )
    ).one()

    tickets = (
        await db.execute(
            select(CustomerServiceTicket)
            .where(CustomerServiceTicket.customer_name == name)
            .order_by(CustomerServiceTicket.synced_at.desc().nulls_last())
            .limit(3)
        )
    ).scalars().all()

    doc_count = (
        await db.execute(
            select(func.count())
            .select_from(Document)
            .where(Document.customer_name_raw == name, Document.status == "active")
        )
    ).scalar_one()

    return {
        "tool": "get_customer_360",
        "customer": name,
        "profile": {
            "nickName": profile.customer_nick_name if profile else None,
            "status": profile.customer_status if profile else None,
            "level": profile.customer_level if profile else None,
            "industry": {
                "l1": profile.industry_l1 if profile else None,
                "l2": profile.industry_l2 if profile else None,
            },
            "employees": profile.employee_range if profile else None,
            "effectiveArrCny": float(profile.effective_arr_cny)
            if profile and profile.effective_arr_cny is not None
            else None,
            "usageDepth": profile.usage_depth if profile else None,
            "riskType": profile.risk_type if profile else None,
            "masterAgreement": {
                "status": profile.master_agreement_status if profile else None,
                "expiry": profile.master_agreement_expiry_date.isoformat()
                if profile and profile.master_agreement_expiry_date
                else None,
            },
            "kdmCount": profile.kdm_count if profile else None,
        },
        "assignments": {
            "fde": assignment.fde_name if assignment else None,
            "fdeB": assignment.fde_b_name if assignment else None,
            "csm": assignment.csm_name if assignment else None,
            "rm": assignment.rm_name if assignment else None,
        },
        "usage90d": {"total": int(usage.total or 0), "days": int(usage.days or 0)},
        "quota": {
            "aiGeneral": ai_general,
            "ailySpecial": aily_special,
            "scrapeTime": summary_row.scrape_time.isoformat()
            if summary_row and summary_row.scrape_time
            else None,
        },
        "contacts": {"total": int(contacts.total or 0), "kdm": int(contacts.kdm or 0)},
        "serviceTickets": [
            {
                "no": ticket.service_ticket_no,
                "status": ticket.service_status,
                "arrCny": float(ticket.service_product_arr_cny)
                if ticket.service_product_arr_cny is not None
                else None,
                "risk": ticket.service_risk or ticket.business_risk,
            }
            for ticket in tickets
        ],
        "documents": int(doc_count or 0),
        "anchor": anchor.isoformat(),
    }


async def tool_query_usage(
    db: AsyncSession,
    scope: set[uuid.UUID] | None,
    *,
    names: list[str],
    all_customers: bool,
    start: date,
    end: date,
    product: str | None,
    anchor: date,
    want_chart: bool,
) -> dict:
    for name in names:
        await _assert_visible(db, scope, name)

    if product and product in PRODUCT_COLUMN:
        column = getattr(CustomerAiQuota, PRODUCT_COLUMN[product])
        value_expr = func.coalesce(column, 0)
    else:
        value_expr = series_total_expr()

    filters = [
        CustomerAiQuota.record_date >= start,
        CustomerAiQuota.record_date <= end,
    ]
    if names:
        filters.append(CustomerAiQuota.customer_name.in_(names))

    stmt = select(
        CustomerAiQuota.record_date, func.sum(value_expr).label("value")
    ).where(*filters)
    stmt = _scope_filter(stmt, scope)
    stmt = stmt.group_by(CustomerAiQuota.record_date).order_by(CustomerAiQuota.record_date)
    daily_rows = (await db.execute(stmt)).all()
    total = int(sum(row.value or 0 for row in daily_rows))
    days = len(daily_rows)

    prior_end = start - timedelta(days=1)
    prior_start = prior_end - timedelta(days=max(days - 1, 0))
    prior_stmt = select(func.coalesce(func.sum(value_expr), 0)).where(
        CustomerAiQuota.record_date >= prior_start,
        CustomerAiQuota.record_date <= prior_end,
    )
    if names:
        prior_stmt = prior_stmt.where(CustomerAiQuota.customer_name.in_(names))
    prior_total = int((await db.execute(_scope_filter(prior_stmt, scope))).scalar_one() or 0)

    product_rows = (
        await db.execute(
            _scope_filter(
                select(
                    *[
                        func.coalesce(func.sum(getattr(CustomerAiQuota, column)), 0).label(column)
                        for column, _ in SERIES
                    ]
                ).where(*filters),
                scope,
            )
        )
    ).one()
    product_totals = [
        {"product": label, "total": int(getattr(product_rows, column) or 0)}
        for column, label in SERIES
        if int(getattr(product_rows, column) or 0) > 0
    ]
    product_totals.sort(key=lambda item: item["total"], reverse=True)

    per_customer = []
    if not names:
        customer_stmt = select(
            CustomerAiQuota.customer_name, func.sum(value_expr).label("value")
        ).where(*filters)
        customer_stmt = _scope_filter(customer_stmt, scope)
        customer_stmt = (
            customer_stmt.group_by(CustomerAiQuota.customer_name)
            .order_by(func.sum(value_expr).desc())
            .limit(10)
        )
        per_customer = [
            {"customer": row.customer_name, "total": int(row.value or 0)}
            for row in (await db.execute(customer_stmt)).all()
        ]

    points = _bucket([(row.record_date, int(row.value or 0)) for row in daily_rows])
    payload = {
        "tool": "query_usage",
        "range": {"start": start.isoformat(), "end": end.isoformat()},
        "anchor": anchor.isoformat(),
        "customers": names or (["全部可见客户（聚合）"] if all_customers or not names else []),
        "product": product,
        "kpi": {
            "total": total,
            "avgDaily": round(total / days) if days else 0,
            "days": days,
            "previousTotal": prior_total,
            "changePct": round((total - prior_total) / prior_total * 100, 1)
            if prior_total > 0
            else None,
        },
        "productTotals": product_totals,
        "topCustomers": per_customer,
        "series": points,
        "unit": product or "全部产品",
    }
    if want_chart:
        title = f"{'、'.join(names[:3]) if names else '全部可见客户'}{product or ''}日用量"
        payload["chart"] = _chart_option(title, points)
    return payload


async def tool_quota_alerts(
    db: AsyncSession,
    scope: set[uuid.UUID] | None,
    *,
    anchor: date,
    limit: int = 10,
) -> dict:
    stmt = select(CustomerAiQuotaSummary).order_by(
        CustomerAiQuotaSummary.customer_name,
        CustomerAiQuotaSummary.scrape_time.desc().nulls_last(),
        CustomerAiQuotaSummary.synced_at.desc().nulls_last(),
    )
    stmt = stmt.ext(pg_distinct_on(CustomerAiQuotaSummary.customer_name))
    summaries = (await db.execute(stmt)).scalars().all()

    visible_names: set[str] | None = None
    if scope is not None:
        visible_names = set(
            (
                await db.execute(
                    select(Customer.customer_name).where(Customer.id.in_(scope))
                )
            ).scalars().all()
        )

    rows = []
    for row in summaries:
        if visible_names is not None and row.customer_name not in visible_names:
            continue
        metrics = [
            ("aiGeneral", _metric(row, "ai_general")),
            ("ailySpecial", _metric(row, "aily_special")),
        ]
        scored = []
        for key, metric in metrics:
            if not metric:
                continue
            burn = _burn_rate(metric)
            forecast_progress = metric["forecastProgress"]
            scored.append((key, metric, burn, forecast_progress))
        if not scored:
            continue
        scored.sort(
            key=lambda item: (
                item[3] is not None,
                item[3] if item[3] is not None else -1,
                item[2] if item[2] is not None else -1,
            ),
            reverse=True,
        )
        key, metric, burn, forecast_progress = scored[0]
        if forecast_progress is None and burn is None:
            continue
        severity = "ok"
        if (forecast_progress or 0) >= 100 or (burn or 0) >= 1.5:
            severity = "critical"
        elif (forecast_progress or 0) >= 80 or (burn or 0) >= 1.2:
            severity = "warning"
        elif (forecast_progress or 0) >= 50:
            severity = "watch"
        if severity == "ok":
            continue
        rows.append(
            {
                "customer": row.customer_name,
                "metric": key,
                "severity": severity,
                "forecastProgress": round(forecast_progress, 1)
                if forecast_progress is not None
                else None,
                "burnRate": round(burn, 2) if burn is not None else None,
                "serviceEndDate": metric["serviceEndDate"],
                "quotaRemainingDays": metric["quotaRemainingDays"],
                "totalQuota": metric["totalQuota"],
            }
        )

    order = {"critical": 0, "warning": 1, "watch": 2}
    rows.sort(
        key=lambda item: (
            order[item["severity"]],
            -(item["forecastProgress"] or 0),
            -(item["burnRate"] or 0),
        )
    )
    return {
        "tool": "get_quota_alerts",
        "anchor": anchor.isoformat(),
        "thresholds": "预测进度 ≥100% 或 burn ≥1.5 为 critical；≥80% / ≥1.2 为 warning；≥50% 为 watch",
        "count": len(rows),
        "rows": rows[:limit],
    }


async def tool_forecast_usage(
    db: AsyncSession,
    scope: set[uuid.UUID] | None,
    *,
    names: list[str],
    all_customers: bool,
    horizon_days: int,
    anchor: date,
) -> dict:
    for name in names:
        await _assert_visible(db, scope, name)
    start = anchor - timedelta(days=55)
    stmt = select(
        CustomerAiQuota.record_date, series_total_sum().label("value")
    ).where(
        CustomerAiQuota.record_date >= start,
        CustomerAiQuota.record_date <= anchor,
    )
    if names:
        stmt = stmt.where(CustomerAiQuota.customer_name.in_(names))
    stmt = _scope_filter(stmt, scope)
    stmt = stmt.group_by(CustomerAiQuota.record_date).order_by(CustomerAiQuota.record_date)
    points = [
        SeriesPoint(day=row.record_date, value=float(row.value or 0))
        for row in (await db.execute(stmt)).all()
    ]
    result = forecast(points, anchor=anchor, horizon_days=horizon_days)
    subject = "、".join(names) if names else "全部可见客户（聚合）"
    result.update(
        {
            "tool": "forecast_usage",
            "customer": subject,
            "allCustomers": not names,
            "chart": _chart_option(
                f"{subject} 未来 {horizon_days} 天用量预测",
                [
                    {"date": point["date"], "value": point["value"]}
                    for point in result["points"]
                ],
            ),
            "disclaimer": "预测基于历史日用量（周内季节性 + 线性趋势），非承诺值；低置信度时请结合业务判断。",
        }
    )
    return result


async def _opportunity_inputs(db: AsyncSession, name: str) -> dict:
    tickets = (
        await db.execute(
            select(
                CustomerServiceTicket.service_status,
                func.coalesce(func.sum(CustomerServiceTicket.service_product_arr_cny), 0),
            )
            .where(CustomerServiceTicket.customer_name == name)
            .group_by(CustomerServiceTicket.service_status)
        )
    ).all()
    service_arr = float(sum(row[1] or 0 for row in tickets))
    statuses = [row[0] or "" for row in tickets if row[1]]
    profile = (
        await db.execute(
            select(CustomerProfile.effective_arr_cny)
            .where(CustomerProfile.customer_name == name)
            .order_by(CustomerProfile.synced_at.desc().nulls_last())
            .limit(1)
        )
    ).scalar_one_or_none()
    summary_row = (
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
    metrics = [
        metric
        for metric in (
            _metric(summary_row, "ai_general") if summary_row else None,
            _metric(summary_row, "aily_special") if summary_row else None,
        )
        if metric
    ]
    best = None
    for metric in metrics:
        burn = _burn_rate(metric)
        if burn is not None and (best is None or burn > best[0]):
            best = (burn, metric)
    return {
        "service_arr": service_arr,
        "ticket_statuses": statuses,
        "package_arr": float(profile) if profile is not None else None,
        "forecast_progress": best[1]["forecastProgress"] if best else None,
        "time_progress": best[1]["timeProgress"] if best else None,
        "quota_remaining_days": best[1]["quotaRemainingDays"] if best else None,
    }


async def tool_score_opportunity(
    db: AsyncSession, name: str, scope: set[uuid.UUID] | None
) -> dict:
    await _assert_visible(db, scope, name)
    inputs = await _opportunity_inputs(db, name)
    result = opportunity.score(
        name,
        service_arr=inputs["service_arr"],
        ticket_statuses=inputs["ticket_statuses"],
        package_arr=inputs["package_arr"],
        forecast_progress=inputs["forecast_progress"],
        time_progress=inputs["time_progress"],
        quota_remaining_days=inputs["quota_remaining_days"],
    )
    return {
        "tool": "score_opportunity",
        "customer": name,
        "conservative": result.conservative,
        "neutral": result.neutral,
        "aggressive": result.aggressive,
        "tiers": result.tiers,
        "notes": result.notes,
        "inputSnapshot": inputs,
    }


async def tool_portfolio(
    db: AsyncSession,
    scope: set[uuid.UUID] | None,
    *,
    anchor: date,
    limit: int = 30,
) -> dict:
    window_start = anchor - timedelta(days=89)
    recent_start = anchor - timedelta(days=29)
    prior_start = anchor - timedelta(days=59)

    summaries = (
        await db.execute(
            select(CustomerAiQuotaSummary)
            .order_by(
                CustomerAiQuotaSummary.customer_name,
                CustomerAiQuotaSummary.scrape_time.desc().nulls_last(),
                CustomerAiQuotaSummary.synced_at.desc().nulls_last(),
            )
            .ext(pg_distinct_on(CustomerAiQuotaSummary.customer_name))
        )
    ).scalars().all()

    usage_stmt = (
        select(
            CustomerAiQuota.customer_name,
            series_total_sum().label("value"),
        )
        .where(CustomerAiQuota.record_date >= window_start, CustomerAiQuota.record_date <= anchor)
        .group_by(CustomerAiQuota.customer_name)
    )
    usage_stmt = _scope_filter(usage_stmt, scope)
    usage90 = {row.customer_name: int(row.value or 0) for row in (await db.execute(usage_stmt)).all()}

    async def _window_sums(start: date, end: date) -> dict[str, int]:
        stmt = (
            select(CustomerAiQuota.customer_name, series_total_sum().label("value"))
            .where(CustomerAiQuota.record_date >= start, CustomerAiQuota.record_date <= end)
            .group_by(CustomerAiQuota.customer_name)
        )
        stmt = _scope_filter(stmt, scope)
        return {
            row.customer_name: int(row.value or 0)
            for row in (await db.execute(stmt)).all()
        }

    recent = await _window_sums(recent_start, anchor)
    prior = await _window_sums(prior_start, recent_start - timedelta(days=1))

    product_stmt = select(
        CustomerAiQuota.customer_name,
        *[
            func.coalesce(func.sum(getattr(CustomerAiQuota, column)), 0).label(column)
            for column, _ in SERIES
        ],
    ).where(CustomerAiQuota.record_date >= window_start, CustomerAiQuota.record_date <= anchor)
    product_stmt = _scope_filter(product_stmt, scope)
    product_stmt = product_stmt.group_by(CustomerAiQuota.customer_name)
    product_rows = {
        row.customer_name: [float(getattr(row, column) or 0) for column, _ in SERIES]
        for row in (await db.execute(product_stmt)).all()
    }

    expiry_rows = (
        await db.execute(
            select(
                CustomerProfile.customer_name, CustomerProfile.master_agreement_expiry_date
            )
            .order_by(
                CustomerProfile.customer_name,
                CustomerProfile.synced_at.desc().nulls_last(),
            )
            .ext(pg_distinct_on(CustomerProfile.customer_name))
        )
    ).all()
    expiry = {row.customer_name: row.master_agreement_expiry_date for row in expiry_rows}

    visible_names: set[str] | None = None
    if scope is not None:
        visible_names = set(
            (
                await db.execute(
                    select(Customer.customer_name).where(Customer.id.in_(scope))
                )
            ).scalars().all()
        )

    rows = []
    for summary in summaries:
        name = summary.customer_name
        if visible_names is not None and name not in visible_names:
            continue
        metrics = [
            metric
            for metric in (
                _metric(summary, "ai_general"),
                _metric(summary, "aily_special"),
            )
            if metric
        ]
        burn = None
        forecast_progress = None
        for metric in metrics:
            candidate = _burn_rate(metric)
            if candidate is not None and (burn is None or candidate > burn):
                burn = candidate
            progress = metric["forecastProgress"]
            if progress is not None and (
                forecast_progress is None or progress > forecast_progress
            ):
                forecast_progress = progress
        recent_value = recent.get(name, 0)
        prior_value = prior.get(name, 0)
        trend = (
            round((recent_value - prior_value) / prior_value, 3) if prior_value > 0 else None
        )
        concentration = portfolio.hhi(product_rows.get(name, []))
        days_left = portfolio.days_until(expiry.get(name), anchor)
        level, reasons = portfolio.classify_customer(
            burn_ratio=burn,
            forecast_progress=forecast_progress,
            trend_30d=trend,
            hhi_90d=concentration,
            days_to_expiry=days_left,
            has_usage=usage90.get(name, 0) > 0,
        )
        rows.append(
            {
                "customer": name,
                "level": level,
                "reasons": reasons,
                "burnRate": round(burn, 2) if burn is not None else None,
                "forecastProgress": round(forecast_progress, 1)
                if forecast_progress is not None
                else None,
                "trend30d": trend,
                "hhi90d": concentration,
                "usage90d": usage90.get(name, 0),
                "daysToExpiry": days_left,
            }
        )

    order = {portfolio.RED: 0, portfolio.YELLOW: 1, portfolio.UNKNOWN: 2, portfolio.GREEN: 3}
    rows.sort(key=lambda item: (order[item["level"]], -(item["usage90d"] or 0)))
    counts = {level: 0 for level in order}
    for row in rows:
        counts[row["level"]] += 1
    return {
        "tool": "portfolio_health",
        "anchor": anchor.isoformat(),
        "thresholds": {
            "burn": "≥1.5 红 / ≥1.2 黄",
            "forecast": "≥100% 红 / ≥80% 黄",
            "trend30d": "≤-50% 红 / ≤-30% 黄",
            "hhi": "≥0.6 黄（单产品依赖）",
            "expiry": "≤90 天红 / ≤180 天黄",
        },
        "counts": counts,
        "rows": rows[:limit],
    }


def _json_safe(value):
    """Convert DB scalars to JSON-safe values for prompts, events and run_steps."""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    return value


async def tool_run_sql(db: AsyncSession, user: User, sql: str) -> dict:
    if user.role not in {"admin", "manager"}:
        raise PermissionError("run_sql 仅对 manager/admin 开放")
    try:
        safe_sql = validate_sql(sql)
    except SQLGuardError as exc:
        return {
            "tool": "run_sql",
            "sql": sql,
            "error": f"SQL 校验未通过：{exc}",
            "columns": [],
            "rows": [],
            "rowCount": 0,
            "limit": MAX_ROWS,
        }
    from app.db.session import get_readonly_session_factory

    factory = get_readonly_session_factory()
    async with factory() as ro:
        try:
            await ro.execute(text("SET TRANSACTION READ ONLY"))
            await ro.execute(text(f"SET LOCAL statement_timeout = '{TIMEOUT_MS}ms'"))
            result = await ro.execute(text(safe_sql))
            columns = list(result.keys())
            rows = [
                {column: _json_safe(value) for column, value in zip(columns, row, strict=True)}
                for row in result.fetchmany(MAX_ROWS)
            ]
        except SQLAlchemyError as exc:
            detail = getattr(exc, "orig", None) or exc
            return {
                "tool": "run_sql",
                "sql": safe_sql,
                "error": f"查询执行失败：{type(exc).__name__} {str(detail)[:300]}",
                "columns": [],
                "rows": [],
                "rowCount": 0,
                "limit": MAX_ROWS,
            }
        finally:
            await ro.rollback()
    return {
        "tool": "run_sql",
        "sql": safe_sql,
        "columns": columns,
        "rows": rows,
        "rowCount": len(rows),
        "limit": MAX_ROWS,
    }


__all__ = [
    "SQLGuardError",
    "get_anchor",
    "tool_customer_360",
    "tool_forecast_usage",
    "tool_portfolio",
    "tool_quota_alerts",
    "tool_query_usage",
    "tool_rag_search",
    "tool_run_sql",
    "tool_score_opportunity",
]
