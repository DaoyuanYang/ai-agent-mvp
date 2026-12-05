"""Chat (SSE), sessions, stop and feedback endpoints."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.cancellation import mark_redis_stop, register
from app.agent.graph import TurnContext, load_history
from app.agent.llm import ChatClient
from app.agent.runtime import get_runtime
from app.agent.tools import get_anchor
from app.auth.deps import get_current_user
from app.core.config import get_settings
from app.db.models.agent import Feedback, Message, Run, Session, User
from app.db.session import get_db, get_session_factory
from app.services.masking import build_masker, build_masker_for_user

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])
sessions_router = APIRouter(prefix="/sessions", tags=["sessions"])
feedback_router = APIRouter(tags=["chat"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, alias="sessionId")


class SessionCreate(BaseModel):
    title: str | None = Field(default=None, max_length=80)


class FeedbackRequest(BaseModel):
    run_id: uuid.UUID = Field(alias="runId")
    rating: int = Field(ge=-1, le=1)
    reason: str | None = Field(default=None, max_length=500)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _now() -> datetime:
    return datetime.now(UTC)


async def _mark_stopped(run_id: uuid.UUID) -> None:
    """Persist a run the client abandoned mid-stream (best effort)."""
    try:
        factory = get_session_factory()
        async with factory() as db:
            run = await db.get(Run, run_id)
            if run is not None and run.status == "running":
                run.status = "stopped"
                run.error_code = "client_disconnected"
                run.finished_at = _now()
                await db.commit()
    except Exception:  # noqa: BLE001 - runs after disconnect, nothing to report to
        log.warning("mark_run_stopped_failed", run_id=str(run_id))


@router.post("")
async def chat(
    body: ChatRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    message = body.message.strip()
    if not message:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "empty message")

    session: Session | None = None
    if body.session_id:
        session = await db.get(Session, body.session_id)
        if session is None or session.deleted_at is not None or session.user_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "session_not_found")
    if session is None:
        session_id = uuid.uuid4().hex
        session = Session(
            id=session_id,
            user_id=user.id,
            title=message[:30],
            langgraph_thread_id=session_id,
        )
        db.add(session)
        await db.flush()

    run = Run(session_id=session.id, user_id=user.id, status="running")
    db.add(run)
    await db.flush()
    db.add(
        Message(
            session_id=session.id,
            run_id=run.id,
            role="user",
            content={"text": message},
        )
    )
    session.updated_at = _now()
    await db.commit()

    session_id, run_id, user_id = session.id, run.id, user.id

    async def generate():
        yield _sse("session", {"sessionId": session_id, "runId": str(run_id)})
        finished = False
        factory = get_session_factory()
        try:
            async with factory() as stream_db:
                stream_user = await stream_db.get(User, user_id)
                run_row = await stream_db.get(Run, run_id)
                session_row = await stream_db.get(Session, session_id)
                if stream_user is None or run_row is None or session_row is None:
                    yield _sse("error", {"message": "会话不存在"})
                    yield _sse("done", {})
                    finished = True
                    return
                from app.services.scope import visible_customer_ids

                scope = await visible_customer_ids(stream_db, stream_user)
                masker = await build_masker(stream_db, scope)
                ctx = TurnContext(
                    db=stream_db,
                    user=stream_user,
                    scope=scope,
                    session=session_row,
                    run=run_row,
                    question=message,
                    history=await load_history(
                        stream_db, session_id, get_settings().agent_max_history
                    ),
                    anchor=await get_anchor(stream_db),
                    client=ChatClient(),
                    cancel=register(run_id),
                    masker=masker,
                )
                runtime = get_runtime()
                try:
                    async for event, data in runtime.run(ctx):
                        yield _sse(event, masker.mask_value(data))
                    finished = True
                except Exception as exc:  # noqa: BLE001 - the stream must always close cleanly
                    log.exception("chat_stream_failed", run_id=str(run_id), error=str(exc))
                    yield _sse("error", {"message": "服务处理失败，请稍后重试。"})
                    run_row.status = "failed"
                    run_row.error_code = "stream_failed"
                    run_row.error_detail = str(exc)[:1000]
                    run_row.finished_at = _now()
                    await stream_db.commit()
                    finished = True
        finally:
            if not finished:
                # The client went away mid-turn (browser closed / tab suspended):
                # the generator is cancelled, so persist the run state in a task
                # that does not inherit the cancellation.
                asyncio.get_running_loop().create_task(_mark_stopped(run_id))
        yield _sse("done", {})

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{run_id}/stop")
async def stop(
    run_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    run = await db.get(Run, run_id)
    if run is None or run.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run_not_found")
    stopped = await get_runtime().stop(run_id)
    await mark_redis_stop(run_id)
    return {"stopped": stopped, "runId": str(run_id)}


@sessions_router.get("")
async def list_sessions(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(50, ge=1, le=200),
) -> dict:
    rows = (
        await db.execute(
            select(Session)
            .where(Session.user_id == user.id, Session.deleted_at.is_(None))
            .order_by(Session.updated_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    counts = {}
    if rows:
        from sqlalchemy import func

        count_rows = (
            await db.execute(
                select(Message.session_id, func.count())
                .where(Message.session_id.in_([row.id for row in rows]))
                .group_by(Message.session_id)
            )
        ).all()
        counts = {session_id: count for session_id, count in count_rows}
    masker = await build_masker_for_user(db, user)
    return {
        "sessions": [
            {
                "id": row.id,
                "title": masker.mask_text(row.title),
                "messageCount": counts.get(row.id, 0),
                "createdAt": row.created_at.isoformat() if row.created_at else None,
                "updatedAt": row.updated_at.isoformat() if row.updated_at else None,
            }
            for row in rows
        ]
    }


@sessions_router.post("")
async def create_session(
    body: SessionCreate | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    masker = await build_masker_for_user(db, user)
    session_id = uuid.uuid4().hex
    title = (body.title if body and body.title else "新会话")[:80]
    session = Session(
        id=session_id,
        user_id=user.id,
        title=masker.mask_text(title),
        langgraph_thread_id=session_id,
    )
    db.add(session)
    await db.commit()
    return {"id": session.id, "title": session.title}


@sessions_router.get("/{session_id}")
async def get_session(
    session_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(200, ge=1, le=500),
) -> dict:
    session = await db.get(Session, session_id)
    if session is None or session.deleted_at is not None or session.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "session_not_found")
    rows = (
        await db.execute(
            select(Message)
            .where(Message.session_id == session_id)
            .order_by(Message.id)
            .limit(limit)
        )
    ).scalars().all()
    masker = await build_masker_for_user(db, user)
    return masker.mask_value(
        {
            "id": session.id,
            "title": session.title,
            "messages": [
                {
                    "id": str(row.id),
                    "runId": str(row.run_id) if row.run_id else None,
                    "role": row.role,
                    "content": row.content,
                    "createdAt": row.created_at.isoformat() if row.created_at else None,
                }
                for row in rows
            ],
        }
    )


@sessions_router.delete("/{session_id}")
async def delete_session(
    session_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    session = await db.get(Session, session_id)
    if session is None or session.deleted_at is not None or session.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "session_not_found")
    session.deleted_at = _now()
    await db.commit()
    return {"deleted": True}


@feedback_router.post("/feedback")
async def feedback(
    body: FeedbackRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    run = await db.get(Run, body.run_id)
    if run is None or run.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run_not_found")
    db.add(
        Feedback(
            run_id=body.run_id,
            user_id=user.id,
            rating=body.rating,
            reason=body.reason,
        )
    )
    await db.commit()
    return {"ok": True}
