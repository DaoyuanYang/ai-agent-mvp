"""Report approval workflow: request -> pending -> approved / rejected -> send.

v1 scope: the only high-risk action is sending a generated customer report
through Feishu. The draft itself is produced in the chat run; approval decides
whether it leaves the platform. Every transition writes `audit_logs`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.masking import NameMasker
from app.db.models.agent import Approval, Notification, Run, User
from app.services.audit import write_audit
from app.services.notify import send_feishu_text

APPROVAL_TTL_HOURS = 24


def _now() -> datetime:
    return datetime.now(UTC)


async def create_report_approval(
    db: AsyncSession,
    *,
    run: Run,
    user: User,
    question: str,
    draft: str,
    citations: list[dict],
    route: dict,
    anchor,
    masker: NameMasker | None = None,
) -> dict:
    idempotency_key = f"report:{run.id}"
    existing = (
        await db.execute(select(Approval).where(Approval.idempotency_key == idempotency_key))
    ).scalar_one_or_none()
    if existing is not None:
        payload = _payload(existing)
        return masker.mask_value(payload) if masker else payload

    if masker is not None:
        question = masker.mask_text(question) or ""
        draft = masker.mask_text(draft) or ""
        citations = masker.mask_value(citations)
        route = masker.mask_value(route)

    title = f"客户运营报告草稿 · {question[:40]}"
    approval = Approval(
        run_id=run.id,
        type="report_send",
        status="pending",
        payload={
            "title": title,
            "question": question,
            "draft": draft,
            "citations": citations,
            "route": route,
            "anchor": anchor.isoformat() if hasattr(anchor, "isoformat") else str(anchor),
        },
        requested_by=user.id,
        assignee_role="manager",
        idempotency_key=idempotency_key,
        expires_at=_now() + timedelta(hours=APPROVAL_TTL_HOURS),
    )
    db.add(approval)
    await db.flush()

    sent, status = await send_feishu_text(
        f"【待审批】{title}\n申请人：{user.name}\n请在平台「审批」页处理，{APPROVAL_TTL_HOURS} 小时内有效。"
    )
    db.add(
        Notification(
            approval_id=approval.id,
            channel="feishu",
            target="webhook",
            payload={"kind": "approval_requested", "title": title},
            status="sent" if sent else status,
            attempts=1,
            sent_at=_now() if sent else None,
            idempotency_key=f"approval-requested:{approval.id}",
        )
    )
    await write_audit(
        db,
        actor_id=user.id,
        action="approval.create",
        resource_type="approval",
        resource_id=str(approval.id),
        detail={"type": "report_send", "runId": str(run.id)},
    )
    await db.commit()
    return _payload(approval)


def _payload(approval: Approval) -> dict:
    payload = approval.payload or {}
    return {
        "approvalId": str(approval.id),
        "runId": str(approval.run_id) if approval.run_id else None,
        "type": approval.type,
        "status": approval.status,
        "title": payload.get("title"),
        "draft": payload.get("draft"),
        "citations": payload.get("citations") or [],
        "expiresAt": approval.expires_at.isoformat() if approval.expires_at else None,
        "requestedBy": str(approval.requested_by),
        "decidedBy": str(approval.decided_by) if approval.decided_by else None,
        "decidedAt": approval.decided_at.isoformat() if approval.decided_at else None,
        "comment": approval.comment,
    }


async def list_approvals(
    db: AsyncSession, *, status: str | None = None, limit: int = 50
) -> list[dict]:
    stmt = select(Approval).order_by(Approval.created_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(Approval.status == status)
    rows = (await db.execute(stmt)).scalars().all()
    return [_payload(row) for row in rows]


async def get_approval(db: AsyncSession, approval_id: uuid.UUID) -> Approval | None:
    return await db.get(Approval, approval_id)


async def decide(
    db: AsyncSession,
    *,
    approval: Approval,
    user: User,
    decision: str,
    comment: str | None,
    masker: NameMasker | None = None,
) -> dict:
    if decision not in {"approved", "rejected"}:
        raise ValueError("decision must be approved or rejected")
    if approval.status != "pending":
        raise ValueError("approval_not_pending")
    if approval.expires_at and approval.expires_at < _now():
        approval.status = "expired"
        await db.commit()
        raise ValueError("approval_expired")
    if approval.requested_by == user.id and user.role != "admin":
        raise PermissionError("cannot_decide_own_request")

    approval.status = decision
    approval.decided_by = user.id
    approval.decided_at = _now()
    approval.comment = comment

    send_status = "skipped"
    if decision == "approved":
        draft = (approval.payload or {}).get("draft", "")
        title = (approval.payload or {}).get("title", "客户运营报告")
        if masker is not None:
            draft = masker.mask_text(draft) or ""
            title = masker.mask_text(title) or "客户运营报告"
        sent, send_status = await send_feishu_text(f"【{title}】\n\n{draft}")
        db.add(
            Notification(
                approval_id=approval.id,
                channel="feishu",
                target="webhook",
                payload={"kind": "report_sent", "title": title},
                status="sent" if sent else send_status,
                attempts=1,
                sent_at=_now() if sent else None,
                idempotency_key=f"report-sent:{approval.id}",
            )
        )

    if approval.run_id:
        run = await db.get(Run, approval.run_id)
        if run is not None and run.status == "waiting_approval":
            run.status = "done" if decision == "approved" else "rejected"

    await write_audit(
        db,
        actor_id=user.id,
        action=f"approval.{decision}",
        resource_type="approval",
        resource_id=str(approval.id),
        detail={"comment": comment, "sendStatus": send_status},
    )
    await db.commit()
    result = _payload(approval)
    if masker is not None:
        result = masker.mask_value(result)
    result["sendStatus"] = send_status
    return result
