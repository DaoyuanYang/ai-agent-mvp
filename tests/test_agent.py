"""Agent tests: routing, SQL guard, analytics formulas, end-to-end turn."""

import asyncio
import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select

from app.agent.graph import TurnContext
from app.agent.llm import FakeChatClient
from app.agent.router import CustomerRef, parse_timeframe, route
from app.agent.runtime import NativeRuntime
from app.agent.tools import get_anchor
from app.analytics.forecast import SeriesPoint, forecast
from app.analytics.opportunity import score as score_opportunity
from app.analytics.portfolio import classify_customer
from app.analytics.sql_guard import SQLGuardError, validate
from app.db.models.agent import Approval, Message, Run, RunStep, Session, User
from app.db.models.biz import Customer, CustomerAiQuota
from app.db.session import dispose_engine, get_session_factory
from app.services import approvals as approvals_service
from app.services.masking import build_masker


class RecordingChatClient(FakeChatClient):
    """Fake client that keeps the exact prompt the agent built."""

    def __init__(self, answer: str = "（离线示例回答）", *, fail: bool = False) -> None:
        super().__init__(answer=answer, fail=fail)
        self.seen_messages: list[dict] = []

    async def stream(self, messages, **kwargs):
        self.seen_messages = messages
        async for item in super().stream(messages, **kwargs):
            yield item

ANCHOR = date(2026, 7, 14)
REFS = [
    CustomerRef(customer_id=uuid.uuid4(), name="谷雨生物科技集团股份有限公司", aliases=["谷雨"]),
    CustomerRef(customer_id=uuid.uuid4(), name="深圳市杉岩数据技术有限公司", aliases=["杉岩"]),
]


def test_router_intents_and_entities():
    r = route("谷雨上个月妙搭用了多少？为什么掉了？", REFS, ANCHOR)
    assert r.intent == "usage_analysis"
    assert r.customer_names == ["谷雨生物科技集团股份有限公司"]
    assert (r.start, r.end) == (date(2026, 6, 1), date(2026, 6, 30))
    assert r.product == "妙搭"
    assert r.with_knowledge is True

    r = route("未来 30 天哪些客户额度会超用？", REFS, ANCHOR)
    assert r.intent == "quota_alerts"
    assert r.all_customers is True

    r = route("深圳杉岩的 AI 使用现状", REFS, ANCHOR)
    assert r.intent == "knowledge"
    assert r.customer_names == ["深圳市杉岩数据技术有限公司"]

    r = route("额度 burn rate 判断标准是什么", REFS, ANCHOR)
    assert r.intent == "knowledge"

    r = route("给我一份杉岩 Q4 续约风险报告", REFS, ANCHOR)
    assert r.intent == "report"

    r = route("画一下这 20 家客户的 90 天用量趋势", REFS, ANCHOR)
    assert r.intent == "usage_analysis"
    assert r.all_customers is True
    assert r.want_chart is True

    r = route("深圳杉岩现在的情况怎么样", REFS, ANCHOR)
    assert r.intent == "customer_360"

    r = route("上个月用了多少", REFS, ANCHOR)
    assert r.intent == "clarify"


def test_router_token_match_without_alias():
    refs = [
        CustomerRef(uuid.uuid4(), "深圳市杉岩数据技术有限公司", []),
        CustomerRef(uuid.uuid4(), "深圳市豪恩科技集团股份有限公司", []),
    ]
    r = route("深圳杉岩的 AI 使用现状", refs, ANCHOR)
    assert r.customer_names == ["深圳市杉岩数据技术有限公司"]
    r = route("豪恩上个月用了多少", refs, ANCHOR)
    assert r.customer_names == ["深圳市豪恩科技集团股份有限公司"]


def test_router_ignores_time_words_in_names():
    refs = [
        CustomerRef(uuid.uuid4(), "谷雨生物科技集团股份有限公司", []),
        CustomerRef(uuid.uuid4(), "芯未来（深圳）科技有限公司", []),
        CustomerRef(uuid.uuid4(), "广州未来一手网络科技有限公司", []),
    ]
    r = route("预测一下谷雨未来 30 天的用量", refs, ANCHOR)
    assert r.intent == "forecast"
    assert r.customer_names == ["谷雨生物科技集团股份有限公司"]


def test_timeframe_parsing():
    assert parse_timeframe("最近30天", ANCHOR) == (date(2026, 6, 15), ANCHOR, False)
    assert parse_timeframe("未来7天", ANCHOR) == (
        date(2026, 7, 15),
        date(2026, 7, 21),
        True,
    )
    start, end, future = parse_timeframe("最近3个月", ANCHOR)
    assert (start, end, future) == (date(2026, 5, 1), ANCHOR, False)
    assert parse_timeframe("今年", ANCHOR) == (date(2026, 1, 1), ANCHOR, False)


def test_sql_guard():
    assert validate("select * from biz.customers limit 5").lower().startswith("select")
    assert "limit 200" in validate("select * from biz.customers").lower()
    with pytest.raises(SQLGuardError):
        validate("delete from biz.customers")
    with pytest.raises(SQLGuardError):
        validate("select * from agent.users")
    with pytest.raises(SQLGuardError):
        validate("select 1; select 2")
    with pytest.raises(SQLGuardError):
        validate("select * from biz.customers where 1=1 or pg_sleep(5) is null")
    with pytest.raises(SQLGuardError):
        validate("select * from customers")
    assert validate(
        "with x as (select * from biz.customers) select count(*) from x"
    ).startswith("with")


def test_forecast_shape_and_determinism():
    points = [
        SeriesPoint(ANCHOR - timedelta(days=offset), 100.0 + 10 * ((offset * 7) % 5))
        for offset in range(56)
    ]
    first = forecast(points, anchor=ANCHOR, horizon_days=30)
    second = forecast(points, anchor=ANCHOR, horizon_days=30)
    assert first == second
    assert len(first["points"]) == 30
    assert first["total"] > 0
    assert all(p["lower"] <= p["value"] <= p["upper"] for p in first["points"])
    assert first["confidence"] in {"high", "medium", "low"}


def test_opportunity_formulas():
    result = score_opportunity(
        "示例客户",
        service_arr=1_000_000,
        ticket_statuses=["服务中"],
        package_arr=1_000_000,
        forecast_progress=150,
        time_progress=50,
        quota_remaining_days=20,
    )
    assert result.tiers[0]["value"] == 900_000
    assert result.tiers[1]["value"] == 300_000  # capped at 30% of package ARR
    assert result.conservative == 900_000
    assert result.neutral == 1_200_000
    assert result.aggressive == 1_200_000

    handover = score_opportunity(
        "示例客户",
        service_arr=1_000_000,
        ticket_statuses=["交接中"],
        package_arr=None,
        forecast_progress=None,
        time_progress=None,
        quota_remaining_days=None,
    )
    assert handover.conservative == 500_000


def test_portfolio_thresholds():
    level, reasons = classify_customer(
        burn_ratio=1.6,
        forecast_progress=120,
        trend_30d=None,
        hhi_90d=None,
        days_to_expiry=None,
        has_usage=True,
    )
    assert level == "red"
    assert {reason["code"] for reason in reasons} == {"burn", "forecast"}

    level, _ = classify_customer(
        burn_ratio=0.9,
        forecast_progress=40,
        trend_30d=-0.32,
        hhi_90d=0.7,
        days_to_expiry=200,
        has_usage=True,
    )
    assert level == "yellow"

    level, _ = classify_customer(
        burn_ratio=0.5,
        forecast_progress=10,
        trend_30d=0.1,
        hhi_90d=0.2,
        days_to_expiry=400,
        has_usage=True,
    )
    assert level == "green"


# --- database-backed turn tests -------------------------------------------


@pytest.fixture
async def env():
    suffix = uuid.uuid4().hex[:8]
    factory = get_session_factory()
    async with factory() as db:
        admin = User(
            feishu_open_id=f"dev:agent-admin-{suffix}",
            name=f"Agent管理员-{suffix}",
            role="admin",
        )
        manager = User(
            feishu_open_id=f"dev:agent-manager-{suffix}",
            name=f"Agent经理-{suffix}",
            role="manager",
        )
        member = User(
            feishu_open_id=f"dev:agent-member-{suffix}",
            name=f"Agent成员-{suffix}",
            role="member",
        )
        db.add_all([admin, manager, member])
        await db.flush()

        sessions = []
        for user in (admin, manager, member):
            session = Session(
                id=uuid.uuid4().hex,
                user_id=user.id,
                title="测试会话",
                langgraph_thread_id="test",
            )
            db.add(session)
            sessions.append(session)

        # Turn tests need at least one customer with usage so that router/tool
        # lookups resolve; CI has no imported production snapshot.
        customer_name = f"Agent测试客户-{suffix}"
        customer = Customer(customer_name=customer_name)
        db.add(customer)
        await db.flush()
        quota_ids = [f"agent-quota-{suffix}-1", f"agent-quota-{suffix}-2"]
        db.add_all(
            [
                CustomerAiQuota(
                    record_id=quota_ids[0],
                    customer_id=customer.id,
                    customer_name=customer_name,
                    record_date=date(2026, 6, 15),
                    total=120,
                    miaoda=80,
                    synced_at=datetime(2026, 6, 16, tzinfo=UTC),
                ),
                CustomerAiQuota(
                    record_id=quota_ids[1],
                    customer_id=customer.id,
                    customer_name=customer_name,
                    record_date=date(2026, 7, 10),
                    total=90,
                    miaoda=60,
                    synced_at=datetime(2026, 7, 11, tzinfo=UTC),
                ),
            ]
        )
        await db.commit()

        yield {
            "admin": admin,
            "manager": manager,
            "member": member,
            "sessions": sessions,
            "customer_id": customer.id,
            "customer_name": customer_name,
            "quota_ids": quota_ids,
        }

        ids = [user.id for user in (admin, manager, member)]
        session_ids = [session.id for session in sessions]
        await db.execute(
            delete(Approval).where(
                Approval.run_id.in_(select(Run.id).where(Run.session_id.in_(session_ids)))
            )
        )
        await db.execute(delete(Run).where(Run.session_id.in_(session_ids)))
        await db.execute(delete(Session).where(Session.id.in_(session_ids)))
        await db.execute(
            delete(CustomerAiQuota).where(CustomerAiQuota.record_id.in_(quota_ids))
        )
        await db.execute(delete(Customer).where(Customer.id == customer.id))
        await db.execute(delete(User).where(User.id.in_(ids)))
        await db.commit()
    await dispose_engine()


async def _collect(ctx: TurnContext) -> list[tuple[str, dict]]:
    return [event async for event in NativeRuntime().run(ctx)]


def _ctx(db, user, session, run, question, answer="测试回答 [1]", client=None):
    return TurnContext(
        db=db,
        user=user,
        scope=None,
        session=session,
        run=run,
        question=question,
        history=[],
        anchor=ANCHOR,
        client=client or FakeChatClient(answer),
        cancel=asyncio.Event(),
    )


async def _new_run(db, session, user) -> Run:
    run = Run(session_id=session.id, user_id=user.id, status="running")
    db.add(run)
    await db.flush()
    await db.commit()
    return run


async def test_turn_usage_analysis_persists(env):
    factory = get_session_factory()
    async with factory() as db:
        admin = await db.get(User, env["admin"].id)
        session = await db.get(Session, env["sessions"][0].id)
        run = await _new_run(db, session, admin)
        top = await _top_customer(db)
        ctx = _ctx(db, admin, session, run, f"{top} 上个月用了多少？")

        events = await _collect(ctx)
        kinds = [kind for kind, _ in events]
        assert "step" in kinds
        assert "token" in kinds
        assert kinds[-1] == "final"

        final = dict(events)["final"]
        assert final["status"] == "done"

        await db.refresh(run)
        assert run.status == "done"
        assert run.latency_ms is not None

        message = (
            await db.execute(
                select(Message).where(Message.run_id == run.id, Message.role == "assistant")
            )
        ).scalar_one()
        assert message.content["text"] == "测试回答 [1]"
        steps = (
            await db.execute(select(RunStep).where(RunStep.run_id == run.id))
        ).scalars().all()
        assert steps
        assert any(step.tool == "query_usage" for step in steps)


async def test_turn_quota_alerts_tool(env):
    factory = get_session_factory()
    async with factory() as db:
        admin = await db.get(User, env["admin"].id)
        session = await db.get(Session, env["sessions"][0].id)
        run = await _new_run(db, session, admin)
        ctx = _ctx(db, admin, session, run, "未来 30 天哪些客户额度会超用？")
        events = await _collect(ctx)
        step_events = [data for kind, data in events if kind == "step"]
        assert any(item.get("tool") == "get_quota_alerts" for item in step_events)
        assert dict(events)["final"]["status"] == "done"


async def test_turn_member_scope_blocks_other_customer(env):
    factory = get_session_factory()
    async with factory() as db:
        member = await db.get(User, env["member"].id)
        session = await db.get(Session, env["sessions"][2].id)
        run = await _new_run(db, session, member)
        anchor = await get_anchor(db)
        top = await _top_customer(db)
        ctx = TurnContext(
            db=db,
            user=member,
            scope=set(),  # member with no assigned customers
            session=session,
            run=run,
            question=f"{top} 上个月用了多少？",
            history=[],
            anchor=anchor,
            client=FakeChatClient("测试回答"),
            cancel=asyncio.Event(),
        )
        events = await _collect(ctx)
        tool_steps = [
            data
            for kind, data in events
            if kind == "step" and data.get("tool") == "query_usage" and data.get("status") == "done"
        ]
        assert tool_steps
        assert tool_steps[0]["summary"].get("error", "").endswith("不在你的可见范围内")
        final = dict(events)["final"]
        assert final["status"] == "done"


async def test_report_turn_creates_approval_and_decides(env):
    factory = get_session_factory()
    async with factory() as db:
        admin = await db.get(User, env["admin"].id)
        manager = await db.get(User, env["manager"].id)
        session = await db.get(Session, env["sessions"][1].id)
        run = await _new_run(db, session, manager)
        top = await _top_customer(db)
        ctx = _ctx(db, manager, session, run, f"给我一份{top}的续约风险报告", answer="# 报告草稿\n结论：测试。")
        events = await _collect(ctx)

        approval_events = [data for kind, data in events if kind == "approval_required"]
        assert approval_events
        approval_id = uuid.UUID(approval_events[0]["approvalId"])

        approval = await db.get(Approval, approval_id)
        assert approval is not None and approval.status == "pending"
        await db.refresh(run)
        assert run.status == "waiting_approval"

        with pytest.raises(PermissionError):
            await approvals_service.decide(
                db, approval=approval, user=manager, decision="approved", comment=None
            )

        result = await approvals_service.decide(
            db, approval=approval, user=admin, decision="approved", comment="同意"
        )
        assert result["status"] == "approved"
        assert result["sendStatus"] == "disabled"
        await db.refresh(run)
        assert run.status == "done"


async def test_empty_completion_fails_without_approval(env):
    factory = get_session_factory()
    async with factory() as db:
        admin = await db.get(User, env["admin"].id)
        session = await db.get(Session, env["sessions"][0].id)
        run = await _new_run(db, session, admin)
        top = await _top_customer(db)
        ctx = _ctx(db, admin, session, run, f"给我一份{top}的续约风险报告", answer="")
        events = await _collect(ctx)
        assert not any(kind == "approval_required" for kind, _ in events)
        final = dict(events)["final"]
        assert final["status"] == "failed"
        await db.refresh(run)
        assert run.status == "failed"
        message = (
            await db.execute(
                select(Message).where(Message.run_id == run.id, Message.role == "assistant")
            )
        ).scalar_one()
        assert "思考过程" in message.content["text"]


async def test_stop_event_short_circuits(env):
    factory = get_session_factory()
    async with factory() as db:
        admin = await db.get(User, env["admin"].id)
        session = await db.get(Session, env["sessions"][0].id)
        run = await _new_run(db, session, admin)
        cancel = asyncio.Event()
        cancel.set()
        ctx = TurnContext(
            db=db,
            user=admin,
            scope=None,
            session=session,
            run=run,
            question="深圳杉岩的 AI 使用现状",
            history=[],
            anchor=ANCHOR,
            client=FakeChatClient("不会出现的回答"),
            cancel=cancel,
        )
        events = await _collect(ctx)
        final = dict(events)["final"]
        assert final["status"] == "stopped"
        await db.refresh(run)
        assert run.status == "stopped"


async def _top_customer(db) -> str:
    row = (
        await db.execute(
            select(CustomerAiQuota.customer_name, func.sum(CustomerAiQuota.total))
            .group_by(CustomerAiQuota.customer_name)
            .order_by(func.sum(CustomerAiQuota.total).desc())
            .limit(1)
        )
    ).first()
    if row is None:
        pytest.skip("no biz.customer_ai_quota rows; import the snapshot to run this turn test")
    return row[0]


async def test_turn_masks_prompt_answer_and_events(env):
    factory = get_session_factory()
    async with factory() as db:
        admin = await db.get(User, env["admin"].id)
        session = await db.get(Session, env["sessions"][0].id)
        run = await _new_run(db, session, admin)
        top = await _top_customer(db)
        masker = await build_masker(db, None)
        alias = masker.alias(top)
        assert alias is not None

        client = RecordingChatClient(answer=f"{top} 的用量是 42。")
        ctx = _ctx(
            db,
            admin,
            session,
            run,
            f"{top} 上个月用了多少？",
            client=client,
        )
        events = await _collect(ctx)

        prompt = json.dumps(client.seen_messages, ensure_ascii=False)
        assert top not in prompt
        assert alias in prompt

        for kind, data in events:
            rendered = json.dumps(data, ensure_ascii=False, default=str)
            assert top not in rendered, f"{kind} event leaked the customer name: {rendered}"

        await db.refresh(run)
        assert run.status == "done"
        message = (
            await db.execute(
                select(Message).where(Message.run_id == run.id, Message.role == "assistant")
            )
        ).scalar_one()
        stored = json.dumps(message.content, ensure_ascii=False, default=str)
        assert top not in stored
        assert alias in message.content["text"]


async def test_report_approval_payload_is_masked(env):
    factory = get_session_factory()
    async with factory() as db:
        admin = await db.get(User, env["admin"].id)
        session = await db.get(Session, env["sessions"][0].id)
        run = await _new_run(db, session, admin)
        top = await _top_customer(db)
        masker = await build_masker(db, None)
        alias = masker.alias(top)
        assert alias is not None

        client = RecordingChatClient(answer=f"# 报告草稿\n客户：{top}\n结论：测试。")
        ctx = _ctx(
            db,
            admin,
            session,
            run,
            f"给我一份{top}的续约风险报告",
            client=client,
        )
        events = await _collect(ctx)

        approval_events = [data for kind, data in events if kind == "approval_required"]
        assert approval_events
        assert top not in json.dumps(approval_events[0], ensure_ascii=False, default=str)

        approval = await db.get(Approval, uuid.UUID(approval_events[0]["approvalId"]))
        assert approval is not None
        stored = json.dumps(approval.payload, ensure_ascii=False, default=str)
        assert top not in stored
        assert alias in stored
