"""The agent turn: route -> curated tools -> grounded synthesis -> persist.

This is the executable form of the planned LangGraph topology (router ->
intent node -> synthesize -> approval gate). A plain async generator was
chosen over a graph runtime so stop (<1s), SSE framing and step-level audit
share one code path; the node/tool boundaries match the design so a later
migration to LangGraph only replaces the driver.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import prompts, tools
from app.agent.cancellation import clear as clear_cancel
from app.agent.llm import ChatClient, LLMError, LLMUsage, estimate_cost
from app.agent.router import Route, load_customer_refs
from app.agent.router import route as route_question
from app.agent.sql import extract_sql, generate_sql, looks_like_sql
from app.core.config import get_settings
from app.core.masking import NameMasker, StreamingMasker
from app.db.models.agent import Message, Run, RunStep, Session, User
from app.services.masking import build_masker

log = structlog.get_logger(__name__)


@dataclass
class TurnContext:
    db: AsyncSession
    user: User
    scope: set[uuid.UUID] | None
    session: Session
    run: Run
    question: str
    history: list[dict]
    anchor: date
    client: ChatClient
    cancel: asyncio.Event
    masker: NameMasker | None = None


def _summarize(tool: str, result: dict) -> dict:
    if "error" in result:
        return {"error": result["error"]}
    if tool == "rag_search":
        return {"hits": len(result.get("results", []))}
    if tool == "query_usage":
        return {
            "total": result.get("kpi", {}).get("total"),
            "changePct": result.get("kpi", {}).get("changePct"),
            "customers": result.get("customers", [])[:3],
        }
    if tool == "get_quota_alerts":
        return {"count": result.get("count"), "top": result.get("rows", [])[:3]}
    if tool == "get_customer_360":
        return {"customer": result.get("customer"), "usage90d": result.get("usage90d")}
    if tool == "forecast_usage":
        return {"customer": result.get("customer"), "total": result.get("total")}
    if tool == "score_opportunity":
        return {
            "customer": result.get("customer"),
            "neutral": result.get("neutral"),
        }
    if tool == "portfolio_health":
        return {"counts": result.get("counts")}
    if tool == "run_sql":
        return {"rowCount": result.get("rowCount")}
    return {}


async def _stream_with_stop(
    ctx: TurnContext, messages: list[dict], *, max_tokens: int | None = None
) -> AsyncIterator[dict]:
    """Yield LLM chunks but give the cancel event a 200 ms reaction window."""
    stream = ctx.client.stream(messages, max_tokens=max_tokens).__aiter__()
    pending = asyncio.ensure_future(anext(stream))
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=0.2)
            if ctx.cancel.is_set():
                pending.cancel()
                return
            if not done:
                continue
            try:
                item = pending.result()
            except StopAsyncIteration:
                return
            pending = asyncio.ensure_future(anext(stream))
            yield item
    finally:
        if not pending.done():
            pending.cancel()
        aclose = getattr(stream, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except RuntimeError:
                pass


async def _persist_step(
    ctx: TurnContext, *, node: str | None, tool: str | None, payload: dict, output: dict, latency_ms: int
) -> None:
    ctx.db.add(
        RunStep(
            run_id=ctx.run.id,
            node=node,
            tool=tool,
            input=payload,
            output=output,
            latency_ms=latency_ms,
        )
    )
    await ctx.db.commit()


def _usage_or_estimate(usage: LLMUsage, answer: str) -> LLMUsage:
    if usage.prompt_tokens or usage.completion_tokens:
        return usage
    return LLMUsage(prompt_tokens=0, completion_tokens=max(1, len(answer)))


async def run_turn(ctx: TurnContext) -> AsyncIterator[tuple[str, dict]]:
    started = time.monotonic()
    first_token_ms: int | None = None
    usage = LLMUsage()
    citations: list[dict] = []
    charts: list[dict] = []
    tool_results: list[dict] = []
    answer_parts: list[str] = []
    status = "done"
    error_detail: str | None = None
    approval_payload: dict | None = None
    routed = None
    route_display: dict = {}

    try:
        masker = ctx.masker or await build_masker(ctx.db, ctx.scope)
        refs = await load_customer_refs(ctx.db)
        routing_question = masker.unmask_text(ctx.question) or ctx.question
        routed: Route = route_question(
            routing_question,
            refs,
            ctx.anchor,
            allow_sql=ctx.user.role in {"admin", "manager"},
        )
        route_display = masker.mask_value(routed.as_dict())
        yield "step", {"node": "router", "status": "done", "detail": route_display}
        await _persist_step(
            ctx,
            node="router",
            tool=None,
            payload={"question": ctx.question},
            output=routed.as_dict(),
            latency_ms=int((time.monotonic() - started) * 1000),
        )

        if routed.intent == "clarify":
            text = masker.mask_text(prompts.clarify_answer(ctx.question, route_display)) or ""
            for index in range(0, len(text), 12):
                if ctx.cancel.is_set():
                    status = "stopped"
                    break
                chunk = text[index : index + 12]
                answer_parts.append(chunk)
                yield "token", {"content": chunk, "kind": "content"}
            final_text = "".join(answer_parts)
            await _finish(
                ctx,
                final_text,
                citations=[],
                charts=[],
                usage=usage,
                started=started,
                first_token_ms=first_token_ms,
                status=status,
                error=None,
                route=route_display,
            )
            yield "final", {
                "runId": str(ctx.run.id),
                "status": status,
                "usage": {"promptTokens": 0, "completionTokens": 0, "costCny": 0},
                "latencyMs": int((time.monotonic() - started) * 1000),
                "citations": [],
            }
            return

        yield_events: list[tuple[str, dict]] = []

        async def call_tool(name: str, coro_factory) -> dict:
            nonlocal citations
            t0 = time.monotonic()
            yield_events.append(
                ("step", {"node": "tool", "tool": name, "status": "start"})
            )
            try:
                result = await coro_factory()
            except PermissionError as exc:
                result = {"tool": name, "error": str(exc) or "无权限或客户不可见"}
            except LLMError:
                raise
            except Exception as exc:  # noqa: BLE001 - a tool failure must not kill the turn
                log.warning("agent_tool_failed", tool=name, error=str(exc))
                result = {"tool": name, "error": f"工具执行失败：{type(exc).__name__}"}
            latency = int((time.monotonic() - t0) * 1000)
            tool_results.append(result)
            if name == "rag_search":
                for citation in result.get("citations", []):
                    key = (citation.get("documentId"), citation.get("section"))
                    if all(
                        (existing.get("documentId"), existing.get("section")) != key
                        for existing in citations
                    ):
                        citations.append(citation)
            chart = result.get("chart")
            if chart:
                charts.append(chart)
            await _persist_step(
                ctx, node="tool", tool=name, payload={}, output=result, latency_ms=latency
            )
            yield_events.append(
                (
                    "step",
                    {
                        "node": "tool",
                        "tool": name,
                        "status": "done",
                        "latencyMs": latency,
                        "summary": masker.mask_value(_summarize(name, result)),
                    },
                )
            )
            return result

        if routed.intent == "sql":

            async def _read_database() -> dict:
                nonlocal usage
                candidate = (
                    extract_sql(routing_question)
                    if looks_like_sql(routing_question) or "```" in routing_question
                    else ""
                )
                if not candidate:
                    # The model must only see fake names; unmask the SQL it
                    # returns before executing so filters hit real rows.
                    sql_question = masker.mask_text(ctx.question) or ""
                    generated, sql_usage = await generate_sql(
                        ctx.client,
                        sql_question,
                        ctx.anchor.isoformat(),
                        start=routed.start.isoformat() if routed.start else None,
                        end=routed.end.isoformat() if routed.end else None,
                    )
                    usage = LLMUsage(
                        prompt_tokens=usage.prompt_tokens + sql_usage.prompt_tokens,
                        completion_tokens=usage.completion_tokens + sql_usage.completion_tokens,
                    )
                    candidate = masker.unmask_text(generated) or generated
                if not candidate:
                    return {
                        "tool": "run_sql",
                        "error": "没能把这个请求转换成只读 SQL；请说明要查的表、字段或指标后再试。",
                    }
                return await tools.tool_run_sql(ctx.db, ctx.user, candidate)

            await call_tool("run_sql", _read_database)
        elif routed.intent == "knowledge":
            await call_tool(
                "rag_search",
                lambda: tools.tool_rag_search(
                    ctx.db,
                    routing_question,
                    ctx.scope,
                    customer=routed.customer_names[0] if routed.customer_names else None,
                ),
            )
        elif routed.intent == "customer_360":
            name = routed.customer_names[0]
            await call_tool(
                "get_customer_360",
                lambda: tools.tool_customer_360(ctx.db, name, ctx.scope, ctx.anchor),
            )
            await call_tool(
                "rag_search",
                lambda: tools.tool_rag_search(
                    ctx.db, f"{name} 客户全景 现状 风险 机会", ctx.scope, customer=name
                ),
            )
        elif routed.intent == "usage_analysis":
            start = routed.start or (ctx.anchor - timedelta(days=29))
            end = routed.end or ctx.anchor
            await call_tool(
                "query_usage",
                lambda: tools.tool_query_usage(
                    ctx.db,
                    ctx.scope,
                    names=routed.customer_names,
                    all_customers=routed.all_customers,
                    start=start,
                    end=end,
                    product=routed.product,
                    anchor=ctx.anchor,
                    want_chart=routed.want_chart,
                ),
            )
            if routed.with_knowledge:
                await call_tool(
                    "rag_search",
                    lambda: tools.tool_rag_search(
                        ctx.db,
                        routing_question,
                        ctx.scope,
                        customer=routed.customer_names[0] if routed.customer_names else None,
                    ),
                )
        elif routed.intent == "quota_alerts":
            await call_tool(
                "get_quota_alerts",
                lambda: tools.tool_quota_alerts(ctx.db, ctx.scope, anchor=ctx.anchor),
            )
        elif routed.intent == "forecast":
            horizon = 30
            if routed.end and routed.end > ctx.anchor:
                horizon = (routed.end - ctx.anchor).days
            await call_tool(
                "forecast_usage",
                lambda: tools.tool_forecast_usage(
                    ctx.db,
                    ctx.scope,
                    names=routed.customer_names,
                    all_customers=routed.all_customers,
                    horizon_days=horizon,
                    anchor=ctx.anchor,
                ),
            )
        elif routed.intent == "opportunity":
            for name in routed.customer_names[:3]:
                await call_tool(
                    "score_opportunity",
                    lambda name=name: tools.tool_score_opportunity(ctx.db, name, ctx.scope),
                )
        elif routed.intent == "portfolio":
            await call_tool(
                "portfolio_health",
                lambda: tools.tool_portfolio(ctx.db, ctx.scope, anchor=ctx.anchor),
            )
        elif routed.intent == "report":
            name = routed.customer_names[0] if routed.customer_names else None
            if name:
                await call_tool(
                    "get_customer_360",
                    lambda: tools.tool_customer_360(ctx.db, name, ctx.scope, ctx.anchor),
                )
            await call_tool(
                "query_usage",
                lambda: tools.tool_query_usage(
                    ctx.db,
                    ctx.scope,
                    names=routed.customer_names,
                    all_customers=routed.all_customers or not name,
                    start=ctx.anchor - timedelta(days=89),
                    end=ctx.anchor,
                    product=None,
                    anchor=ctx.anchor,
                    want_chart=True,
                ),
            )
            await call_tool(
                "get_quota_alerts",
                lambda: tools.tool_quota_alerts(ctx.db, ctx.scope, anchor=ctx.anchor, limit=20),
            )
            await call_tool(
                "rag_search",
                lambda: tools.tool_rag_search(
                    ctx.db,
                    f"{name or '客户组合'} 风险 机会 续约 下一步",
                    ctx.scope,
                    customer=name,
                ),
            )

        for event in yield_events:
            yield event

        for citation in citations:
            yield "citation", masker.mask_value(citation)
        for chart in charts:
            yield "chart", {"option": masker.mask_value(chart)}

        if ctx.cancel.is_set():
            status = "stopped"

        masked_question = masker.mask_text(ctx.question) or ""
        masked_tool_results = masker.mask_value(tool_results)
        masked_citations = masker.mask_value(citations)
        masked_history = masker.mask_value(ctx.history)
        messages = prompts.build_messages(
            question=masked_question,
            route=route_display,
            tool_results=masked_tool_results,
            citations=masked_citations,
            history=masked_history,
            anchor=ctx.anchor.isoformat(),
            report=routed.intent == "report",
        )
        content_masker = StreamingMasker(masker)
        reasoning_masker = StreamingMasker(masker)
        if status != "stopped":
            max_tokens = (
                get_settings().llm_max_tokens_report if routed.intent == "report" else None
            )
            async for item in _stream_with_stop(ctx, messages, max_tokens=max_tokens):
                if "delta" in item:
                    if first_token_ms is None:
                        first_token_ms = int((time.monotonic() - started) * 1000)
                    visible = content_masker.feed(item["delta"])
                    if visible:
                        answer_parts.append(visible)
                        yield "token", {"content": visible, "kind": "content"}
                elif "reasoning" in item:
                    visible = reasoning_masker.feed(item["reasoning"])
                    if visible:
                        yield "token", {"content": visible, "kind": "reasoning"}
                elif "usage" in item:
                    stream_usage = _usage_or_estimate(item["usage"], "".join(answer_parts))
                    usage = LLMUsage(
                        prompt_tokens=usage.prompt_tokens + stream_usage.prompt_tokens,
                        completion_tokens=usage.completion_tokens + stream_usage.completion_tokens,
                    )
        tail = content_masker.flush()
        if tail:
            answer_parts.append(tail)
            yield "token", {"content": tail, "kind": "content"}
        reasoning_tail = reasoning_masker.flush()
        if reasoning_tail:
            yield "token", {"content": reasoning_tail, "kind": "reasoning"}
        if ctx.cancel.is_set():
            status = "stopped"

        final_text = "".join(answer_parts)
        masked_charts = masker.mask_value(charts)
        if not final_text.strip() and status == "done":
            # Reasoning models can burn the whole token budget on hidden
            # reasoning and return no visible text. Say so instead of
            # persisting an empty answer.
            status = "failed"
            error_detail = "empty_completion"
            final_text = (
                "模型本轮只返回了思考过程，没有输出正文（可能触及 token 上限）。"
                "请重试，或把问题拆小一些。"
            )
            answer_parts = [final_text]
            yield "error", {"message": final_text, "detail": error_detail}
        if routed.intent == "report" and final_text.strip() and error_detail is None:
            from app.services.approvals import create_report_approval

            approval_payload = await create_report_approval(
                ctx.db,
                run=ctx.run,
                user=ctx.user,
                question=masked_question,
                draft=final_text,
                citations=masked_citations,
                route=route_display,
                anchor=ctx.anchor,
                masker=masker,
            )
            yield "approval_required", approval_payload
            status = "waiting_approval"

        await _finish(
            ctx,
            final_text,
            citations=masked_citations,
            charts=masked_charts,
            usage=usage,
            started=started,
            first_token_ms=first_token_ms,
            status=status,
            error=error_detail,
            route=route_display,
        )
        yield "final", {
            "runId": str(ctx.run.id),
            "status": status,
            "usage": {
                "promptTokens": usage.prompt_tokens,
                "completionTokens": usage.completion_tokens,
                "costCny": estimate_cost(usage),
            },
            "latencyMs": int((time.monotonic() - started) * 1000),
            "citations": masked_citations,
            "approvalId": approval_payload.get("approvalId") if approval_payload else None,
        }
    except LLMError as exc:
        status = "failed"
        error_detail = str(exc)
        log.warning("agent_llm_failed", run_id=str(ctx.run.id), error=error_detail)
        partial = "".join(answer_parts)
        message = "模型服务暂时不可用，请稍后重试。" + (
            f"（已取到数据：{len(tool_results)} 项工具结果可保留）" if tool_results else ""
        )
        yield "error", {"message": message, "detail": error_detail}
        await _finish(
            ctx,
            partial or message,
            citations=masker.mask_value(citations),
            charts=masker.mask_value(charts),
            usage=usage,
            started=started,
            first_token_ms=first_token_ms,
            status=status,
            error=error_detail,
            route=route_display,
        )
        yield "final", {
            "runId": str(ctx.run.id),
            "status": status,
            "usage": {"promptTokens": 0, "completionTokens": 0, "costCny": 0},
            "latencyMs": int((time.monotonic() - started) * 1000),
            "citations": masker.mask_value(citations),
        }
    finally:
        clear_cancel(ctx.run.id)


async def _finish(
    ctx: TurnContext,
    text: str,
    *,
    citations: list[dict],
    charts: list[dict],
    usage: LLMUsage,
    started: float,
    first_token_ms: int | None,
    status: str,
    error: str | None,
    route: dict,
) -> None:
    finished_at = time.monotonic()
    latency_ms = int((finished_at - started) * 1000)
    ctx.run.status = status
    ctx.run.route = route.get("intent")
    ctx.run.model = ctx.client.display_name
    ctx.run.latency_ms = latency_ms
    ctx.run.first_token_ms = first_token_ms
    ctx.run.prompt_tokens = usage.prompt_tokens
    ctx.run.completion_tokens = usage.completion_tokens
    ctx.run.cost_cny = estimate_cost(usage)
    ctx.run.error_code = "llm_error" if error else None
    ctx.run.error_detail = error[:1000] if error else None
    ctx.run.finished_at = _now()

    ctx.db.add(
        Message(
            session_id=ctx.session.id,
            run_id=ctx.run.id,
            role="assistant",
            content={
                "text": text,
                "citations": citations,
                "charts": charts,
                "route": route,
                "status": status,
            },
        )
    )
    ctx.session.updated_at = _now()
    await ctx.db.commit()


def _now():
    from datetime import UTC, datetime

    return datetime.now(UTC)


async def load_history(db: AsyncSession, session_id: str, limit: int = 12) -> list[dict]:
    rows = (
        await db.execute(
            select(Message)
            .where(Message.session_id == session_id)
            .order_by(Message.id.desc())
            .limit(limit)
        )
    ).scalars().all()
    history = []
    for message in reversed(rows):
        text = (message.content or {}).get("text") if isinstance(message.content, dict) else None
        if message.role == "user" and isinstance(message.content, dict):
            text = message.content.get("text")
        if text:
            history.append({"role": message.role, "content": text})
    return history
