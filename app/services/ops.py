"""Ops metrics: run volume, success, latency, cost, quality signals."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import Float, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.agent import (
    Approval,
    Chunk,
    Document,
    EvalCase,
    EvalResult,
    EvalRun,
    Feedback,
    Run,
    User,
)


def _since(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


async def summary(db: AsyncSession, days: int = 7) -> dict:
    since = _since(days)
    base = select(Run).where(Run.started_at >= since).subquery()
    total = (await db.execute(select(func.count()).select_from(base))).scalar_one()
    status_rows = (
        await db.execute(select(base.c.status, func.count()).group_by(base.c.status))
    ).all()
    statuses = {status: count for status, count in status_rows}
    succeeded = sum(count for status, count in statuses.items() if status in {"done", "waiting_approval"})
    failed = statuses.get("failed", 0)
    stopped = statuses.get("stopped", 0)
    terminal = succeeded + failed + stopped
    success_rate = round(succeeded / terminal, 4) if terminal else None

    latency = (
        await db.execute(
            select(
                func.percentile_cont(0.5).within_group(base.c.latency_ms).label("p50"),
                func.percentile_cont(0.95).within_group(base.c.latency_ms).label("p95"),
            ).where(base.c.latency_ms.is_not(None))
        )
    ).one()
    tokens = (
        await db.execute(
            select(
                func.coalesce(func.sum(base.c.prompt_tokens), 0),
                func.coalesce(func.sum(base.c.completion_tokens), 0),
                func.coalesce(func.sum(base.c.cost_cny), 0),
            )
        )
    ).one()
    pending = (
        await db.execute(
            select(func.count()).select_from(Approval).where(Approval.status == "pending")
        )
    ).scalar_one()

    return {
        "windowDays": days,
        "runs": total,
        "statuses": statuses,
        "successRate": success_rate,
        "latencyMs": {
            "p50": round(float(latency.p50), 0) if latency.p50 is not None else None,
            "p95": round(float(latency.p95), 0) if latency.p95 is not None else None,
        },
        "tokens": {"prompt": int(tokens[0]), "completion": int(tokens[1])},
        "costCny": round(float(tokens[2]), 4),
        "pendingApprovals": pending,
    }


async def quality(db: AsyncSession, days: int = 30) -> dict:
    since = _since(days)
    ratings = (
        await db.execute(
            select(Feedback.rating, func.count())
            .where(Feedback.created_at >= since)
            .group_by(Feedback.rating)
        )
    ).all()
    rating_map = {int(rating): count for rating, count in ratings}
    up, down = rating_map.get(1, 0), rating_map.get(-1, 0)
    like_rate = round(up / (up + down), 4) if up + down else None

    approval_rows = (
        await db.execute(
            select(Approval.status, func.count())
            .where(Approval.created_at >= since)
            .group_by(Approval.status)
        )
    ).all()
    approvals = {status: count for status, count in approval_rows}
    decided = approvals.get("approved", 0) + approvals.get("rejected", 0)
    approval_pass_rate = round(approvals.get("approved", 0) / decided, 4) if decided else None

    latest_eval = (
        await db.execute(
            select(EvalRun)
            .where(EvalRun.status == "done")
            .order_by(EvalRun.finished_at.desc().nulls_last())
            .limit(1)
        )
    ).scalar_one_or_none()

    categories = []
    if latest_eval is not None:
        rows = (
            await db.execute(
                select(
                    EvalCase.category,
                    func.count().label("cases"),
                    func.avg(cast(EvalResult.recall_at_10, Float)).label("recall10"),
                    func.avg(cast(EvalResult.mrr, Float)).label("mrr"),
                )
                .join(EvalResult, EvalResult.case_id == EvalCase.id)
                .where(EvalResult.eval_run_id == latest_eval.id)
                .group_by(EvalCase.category)
            )
        ).all()
        categories = [
            {
                "category": row.category,
                "cases": int(row.cases),
                "recall10": round(float(row.recall10), 4) if row.recall10 is not None else None,
                "mrr": round(float(row.mrr), 4) if row.mrr is not None else None,
            }
            for row in rows
        ]

    documents = (await db.execute(select(func.count()).select_from(Document).where(Document.status == "active"))).scalar_one()
    chunks = (await db.execute(select(func.count()).select_from(Chunk))).scalar_one()
    embedded = (
        await db.execute(select(func.count()).select_from(Chunk).where(Chunk.embedding.is_not(None)))
    ).scalar_one()

    return {
        "windowDays": days,
        "feedback": {"up": up, "down": down, "likeRate": like_rate},
        "approvals": {**approvals, "passRate": approval_pass_rate},
        "eval": {
            "runId": str(latest_eval.id) if latest_eval else None,
            "finishedAt": latest_eval.finished_at.isoformat()
            if latest_eval and latest_eval.finished_at
            else None,
            "metrics": latest_eval.metrics if latest_eval else None,
            "categories": categories,
        },
        "knowledge": {"documents": int(documents), "chunks": int(chunks), "embedded": int(embedded)},
    }


async def costs(db: AsyncSession, days: int = 30) -> dict:
    since = _since(days)
    run = Run
    daily = (
        await db.execute(
            select(
                func.date(run.started_at).label("day"),
                func.count().label("runs"),
                func.coalesce(func.sum(run.cost_cny), 0).label("cost"),
            )
            .where(run.started_at >= since)
            .group_by(func.date(run.started_at))
            .order_by(func.date(run.started_at))
        )
    ).all()
    by_route = (
        await db.execute(
            select(
                func.coalesce(run.route, "unknown").label("route"),
                func.count().label("runs"),
                func.coalesce(func.sum(run.cost_cny), 0).label("cost"),
            )
            .where(run.started_at >= since)
            .group_by(run.route)
            .order_by(func.sum(run.cost_cny).desc())
        )
    ).all()
    by_user = (
        await db.execute(
            select(
                User.name.label("user"),
                func.count().label("runs"),
                func.coalesce(func.sum(run.cost_cny), 0).label("cost"),
            )
            .join(User, User.id == run.user_id)
            .where(run.started_at >= since)
            .group_by(User.name)
            .order_by(func.sum(run.cost_cny).desc())
            .limit(20)
        )
    ).all()

    return {
        "windowDays": days,
        "daily": [
            {"day": row.day.isoformat(), "runs": int(row.runs), "costCny": round(float(row.cost), 4)}
            for row in daily
        ],
        "byRoute": [
            {"route": row.route, "runs": int(row.runs), "costCny": round(float(row.cost), 4)}
            for row in by_route
        ],
        "byUser": [
            {"user": row.user, "runs": int(row.runs), "costCny": round(float(row.cost), 4)}
            for row in by_user
        ],
    }
