"""Intent routing and entity extraction.

Rules-first on purpose: the four golden question shapes are stable, and a
deterministic router is testable, fast and cannot hallucinate a customer.
The LLM is only used for synthesis, never for routing or numbers.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.biz import Customer
from app.rag.text import normalize_customer_name, tokenize
from app.services.dashboard import SERIES

GENERIC_NAME_TOKENS = {
    "深圳市", "深圳", "上海", "北京", "广州", "杭州", "成都", "武汉", "南京",
    "数据", "技术", "科技", "网络", "信息", "智能", "电子", "软件", "系统",
    "有限", "公司", "股份", "集团", "控股", "实业", "企业", "中国", "广东",
    "商务", "服务", "咨询", "管理", "国际", "发展", "投资", "文化", "传媒",
    # Time words in the question ("未来 30 天") must not pull in companies
    # whose names happen to contain them ("芯未来").
    "未来", "上个月", "上月", "本月", "这个月", "今年", "去年", "最近",
    "过去", "目前", "现在", "今天", "明天", "季度", "年度", "期间",
}

INTENTS = (
    "report",
    "sql",
    "portfolio",
    "opportunity",
    "forecast",
    "quota_alerts",
    "usage_analysis",
    "customer_360",
    "knowledge",
    "clarify",
)

REPORT_WORDS = ("报告", "写一份", "生成一份", "草稿", "出一份")
PORTFOLIO_WORDS = ("红黄绿", "分层", "风险客户", "哪些客户有风险", "客户组合", "健康度")
OPPORTUNITY_WORDS = ("商机", "扩容", "增购", "cross-sell", "crosssell", "升级机会")
FORECAST_WORDS = ("预测", "未来", "接下来", "预计", "会超", "将超", "超用")
QUOTA_WORDS = ("额度", "burn", "预警", "用完", "配额", "危险")
# Explicit direct-database requests; ordinary business questions keep going
# to the curated intents (see `wants_sql`).
SQL_WORDS = ("sql", "查库")
SQL_DB_WORDS = ("数据库", "数据表", "底表", "原始数据")
SQL_RETRIEVAL_WORDS = (
    "查",
    "列出",
    "统计",
    "多少",
    "有哪些",
    "明细",
    "导出",
    "读取",
    "访问",
)
RAW_SQL = re.compile(r"^\s*(?:select|with)\b", re.IGNORECASE)
RAW_SQL_FROM = re.compile(r"\bfrom\b", re.IGNORECASE)


def looks_like_raw_sql(text: str) -> bool:
    """Pasted SQL must reference a table, so "WITH 子句怎么写" stays a question."""
    return RAW_SQL.match(text.strip()) is not None and RAW_SQL_FROM.search(text) is not None


USAGE_WORDS = (
    "用了多少",
    "用量",
    "消耗",
    "趋势",
    "画",
    "图表",
    "对比",
    "掉了",
    "下降",
    "上涨",
    "涨了",
    "环比",
    "同比",
    "明细",
    "多少",
)
KNOWLEDGE_WORDS = (
    "为什么",
    "怎么",
    "如何",
    "是什么",
    "标准",
    "方法",
    "案例",
    "文档",
    "方案",
    "策略",
    "建议",
    "定义",
    "口径",
)
C360_WORDS = ("情况", "画像", "全貌", "关键人", "联系人", "组织", "背景", "续约", "合作历史")

PRODUCT_ALIASES: dict[str, str] = {
    "妙搭": "妙搭",
    "知识问答": "知识问答",
    "智能纪要": "智能纪要",
    "纪要": "智能纪要",
    "多维表格": "多维表格 AI",
    "openclaw": "飞书 OpenClaw",
    "apaas": "飞书 aPaaS",
    "aily": "飞书 aily 智能体",
    "文档ai": "文档 AI 速览",
    "文档 AI": "文档 AI 速览",
}
PRODUCT_LABELS = {label for _, label in SERIES}


@dataclass
class Route:
    intent: str = "knowledge"
    customer_names: list[str] = field(default_factory=list)
    all_customers: bool = False
    start: date | None = None
    end: date | None = None
    future: bool = False
    product: str | None = None
    want_chart: bool = False
    with_knowledge: bool = False
    reason: str = ""

    def as_dict(self) -> dict:
        return {
            "intent": self.intent,
            "customers": self.customer_names,
            "allCustomers": self.all_customers,
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat() if self.end else None,
            "future": self.future,
            "product": self.product,
            "wantChart": self.want_chart,
            "withKnowledge": self.with_knowledge,
        }


@dataclass
class CustomerRef:
    customer_id: uuid.UUID
    name: str
    aliases: list[str]


async def load_customer_refs(db: AsyncSession) -> list[CustomerRef]:
    rows = (await db.execute(select(Customer.id, Customer.customer_name, Customer.aliases))).all()
    return [
        CustomerRef(customer_id=row.id, name=row.customer_name, aliases=list(row.aliases or []))
        for row in rows
        if row.customer_name
    ]


def match_customers(question: str, refs: list[CustomerRef]) -> list[str]:
    """Find canonical customer names mentioned in the question.

    Exact / alias substring matches first (longest wins so "上海新黄浦" beats
    "新黄浦"), then normalized-name containment.
    """
    lowered = question
    candidates: list[tuple[int, str]] = []
    for ref in refs:
        names = [ref.name, *ref.aliases]
        for name in names:
            name = (name or "").strip()
            if name and name in lowered:
                candidates.append((len(name), ref.name))
    if candidates:
        candidates.sort(reverse=True)
        ordered: list[str] = []
        for _, canonical in candidates:
            if canonical not in ordered:
                ordered.append(canonical)
        return ordered[:5]

    normalized_question = normalize_customer_name(question)
    for ref in refs:
        normalized = normalize_customer_name(ref.name)
        if len(normalized) >= 3 and normalized in normalized_question:
            candidates.append((len(normalized), ref.name))
    if candidates:
        candidates.sort(reverse=True)
        return [canonical for _, canonical in candidates[:5]]

    # Last pass: distinctive name tokens ("杉岩", "谷雨", "吉比特") appearing
    # inside the question, e.g. "深圳杉岩的 AI 使用现状" with no aliases.
    token_candidates: list[tuple[int, str]] = []
    for ref in refs:
        for token in tokenize(ref.name):
            if len(token) < 2 or token in GENERIC_NAME_TOKENS:
                continue
            if token in question:
                token_candidates.append((len(token), ref.name))
    token_candidates.sort(reverse=True)
    ordered = []
    for _, canonical in token_candidates:
        if canonical not in ordered:
            ordered.append(canonical)
    return ordered[:5]


_DATE_PATTERNS = (
    (re.compile(r"(最近|近|过去)\s*(\d{1,3})\s*天"), "days_back"),
    (re.compile(r"(未来|接下来|今后)\s*(\d{1,3})\s*天"), "days_forward"),
    (re.compile(r"(最近|近|过去)\s*(\d{1,2})\s*(个)?月"), "months_back"),
    (re.compile(r"(未来|接下来)\s*(\d{1,2})\s*(个)?月"), "months_forward"),
)


def parse_timeframe(question: str, anchor: date) -> tuple[date | None, date | None, bool]:
    """Resolve a time phrase against the data edge (not wall-clock today)."""
    if "上个月" in question or "上月" in question:
        first_this = anchor.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        return last_prev.replace(day=1), last_prev, False
    if "本月" in question or "这个月" in question:
        return anchor.replace(day=1), anchor, False
    if "今年" in question:
        return date(anchor.year, 1, 1), anchor, False
    for pattern, kind in _DATE_PATTERNS:
        match = pattern.search(question)
        if not match:
            continue
        amount = int(match.group(2))
        if kind == "days_back":
            return anchor - timedelta(days=amount - 1), anchor, False
        if kind == "days_forward":
            return anchor + timedelta(days=1), anchor + timedelta(days=amount), True
        if kind == "months_back":
            start = anchor.replace(day=1)
            for _ in range(amount - 1):
                start = (start - timedelta(days=1)).replace(day=1)
            return start, anchor, False
        if kind == "months_forward":
            return anchor + timedelta(days=1), anchor + timedelta(days=30 * amount), True
    return None, None, False


def detect_product(question: str) -> str | None:
    lowered = question.lower()
    for label in sorted(PRODUCT_LABELS, key=len, reverse=True):
        if label.lower() in lowered:
            return label
    for alias, label in PRODUCT_ALIASES.items():
        if alias.lower() in lowered:
            return label
    return None


def _has(question: str, words: tuple[str, ...]) -> bool:
    lowered = question.lower()
    return any(word.lower() in lowered for word in words)


def wants_sql(question: str) -> bool:
    """True for an explicit request to read the database directly.

    Deliberately narrow: pasted SQL, the word "SQL"/"查库", or a database
    word paired with a retrieval verb. "数据库为什么没数据" stays a
    knowledge question.
    """
    text = question.strip()
    if looks_like_raw_sql(text) or _has(text, SQL_WORDS):
        return True
    return _has(text, SQL_DB_WORDS) and _has(text, SQL_RETRIEVAL_WORDS)


def classify(question: str, *, allow_sql: bool = True) -> str:
    raw_sql = looks_like_raw_sql(question)
    if _has(question, REPORT_WORDS) and not raw_sql:
        return "report"
    if allow_sql and (raw_sql or wants_sql(question)):
        return "sql"
    if _has(question, PORTFOLIO_WORDS):
        return "portfolio"
    if _has(question, OPPORTUNITY_WORDS):
        return "opportunity"
    # "额度 burn rate 判断标准" is a definitional question, not a live alert.
    if _has(question, ("标准", "定义", "口径", "方法论")) and not _has(
        question, ("多少", "目前", "现在", "哪些", "哪几家", "预测", "未来")
    ):
        return "knowledge"
    if _has(question, FORECAST_WORDS) and _has(question, QUOTA_WORDS):
        return "quota_alerts"
    if _has(question, FORECAST_WORDS):
        return "forecast"
    if _has(question, QUOTA_WORDS):
        return "quota_alerts"
    if _has(question, USAGE_WORDS):
        return "usage_analysis"
    if _has(question, C360_WORDS):
        return "customer_360"
    if _has(question, KNOWLEDGE_WORDS):
        return "knowledge"
    return "knowledge"


def route(
    question: str,
    refs: list[CustomerRef],
    anchor: date,
    *,
    allow_sql: bool = True,
) -> Route:
    question = question.strip()
    result = Route()
    result.intent = classify(question, allow_sql=allow_sql)
    mentioned = match_customers(question, refs)
    result.customer_names = mentioned
    result.all_customers = _has(
        question, ("全部客户", "所有客户", "整体", "全量", "哪几家", "哪些客户")
    ) or re.search(r"\d{1,4}\s*家客户", question) is not None
    result.start, result.end, result.future = parse_timeframe(question, anchor)
    result.product = detect_product(question)
    result.want_chart = _has(question, ("画", "图", "趋势", "曲线"))

    if result.intent in ("usage_analysis", "customer_360", "forecast", "opportunity", "report"):
        result.with_knowledge = _has(
            question, ("为什么", "原因", "归因", "风险", "现状", "背景")
        ) or result.intent in ("customer_360", "report")

    if not question:
        result.intent = "clarify"
        result.reason = "empty question"
    elif result.intent in ("usage_analysis", "customer_360", "forecast", "opportunity") and not (
        mentioned or result.all_customers
    ):
        # Numbers need a subject; asking back beats fabricating a scope.
        result.reason = "no customer matched"
        result.intent = "clarify"
    return result
