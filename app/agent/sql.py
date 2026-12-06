"""Natural-language -> read-only SQL for the explicit `sql` intent.

The curated tools cover the golden questions; this is the documented escape
hatch for managers/admins. The model authors a single SELECT/WITH against the
whitelisted `biz` tables, then `app.analytics.sql_guard` re-validates the
statement and `tool_run_sql` executes it on the read-only connection. The
model never sees or computes the numbers itself.
"""

from __future__ import annotations

import re

from app.agent.llm import ChatClient, LLMUsage
from app.analytics.sql_guard import ALLOWED_TABLES
from app.db import models  # noqa: F401  (register biz tables with metadata)
from app.db.base import Base

# Table-level hints the column names alone cannot convey.
TABLE_NOTES: dict[str, str] = {
    "biz.customers": "客户主表，一行一个客户；customer_name 是客户全称，aliases 是别名数组。",
    "biz.customer_ai_quota": (
        "按客户 × 日期的 AI 用量宽表；record_date 是数据日期，total 是 13 个产品列合计，"
        "miaoda/bitable_ai/... 等 13 列分别是各产品当日用量。"
    ),
    "biz.customer_ai_quota_summary": (
        "配额快照历史（同一客户可能多行）：ai_general_* / aily_special_* 的总额度、"
        "时间进度、预测进度与服务起止日；取最新快照时按 customer_name 分组、"
        "scrape_time/synced_at 倒序取第一行。"
    ),
    "biz.customer_profile": "客户画像：行业、ARR、客户状态、风险、主协议到期等；同名多行取最新。",
    "biz.customer_assignments": "客户归属：fde_name / fde_b_name / csm_name / rm_name。",
    "biz.customer_quota_entitlement": "客户资源额度与已用量（存储、会议、自动化、OpenAPI 等）。",
    "biz.customer_contact": "客户联系人；kdm=true 表示关键决策人。",
    "biz.customer_service_ticket": "服务单/商机：服务状态、产品 ARR、风险。",
}

# Notes for columns whose meaning is not obvious from the name.
COLUMN_NOTES: dict[str, str] = {
    "customer_name": "客户全称",
    "record_date": "数据日期",
    "synced_at": "同步时间",
    "scrape_time": "采集时间",
    "total": "当日合计用量",
    "miaoda": "妙搭",
    "bitable_ai": "多维表格 AI",
    "doc_ai_summary": "文档 AI 速览",
    "smart_minutes": "智能纪要",
    "knowledge_qa": "知识问答",
    "feishu_openclaw": "飞书 OpenClaw",
    "feishu_apaas": "飞书 aPaaS",
    "aily_pro": "飞书 aily 专业版",
    "aily_dedicated": "飞书 aily 专用额度",
    "aily_app": "飞书 aily 应用",
    "aily_companion": "飞书 aily 智能伙伴",
    "aily_agent": "飞书 aily 智能体",
    "feishu_project_ai": "飞书项目 AI",
    "ai_general_total_quota": "AI 通用额度总量",
    "ai_general_forecast_progress": "AI 通用额度预测进度（0–1）",
    "ai_general_time_progress": "AI 通用额度时间进度（0–1）",
    "aily_special_total_quota": "aily 专用额度总量",
    "aily_special_forecast_progress": "aily 专用额度预测进度（0–1）",
    "aily_special_time_progress": "aily 专用额度时间进度（0–1）",
    "effective_arr_cny": "有效 ARR（人民币）",
    "industry_l1": "一级行业",
    "industry_l2": "二级行业",
    "master_agreement_expiry_date": "主协议到期日",
    "service_status": "服务单状态",
    "service_product_arr_cny": "服务单产品 ARR（人民币）",
    "kdm": "是否关键决策人",
    "fde_name": "FDE",
    "fde_b_name": "FDE-B",
    "csm_name": "CSM",
    "rm_name": "RM",
}

_RAW_SQL = re.compile(r"^\s*(?:select|with)\b", re.IGNORECASE)
_FENCE = re.compile(r"```(?:sql)?\s*(.+?)```", re.IGNORECASE | re.DOTALL)
_LABEL = re.compile(r"^(?:sql|query)\s*[:：]\s*", re.IGNORECASE)


def looks_like_sql(text: str) -> bool:
    """True when the user pasted a query that references a table."""
    stripped = text.strip()
    return _RAW_SQL.match(stripped) is not None and re.search(
        r"\bfrom\b", stripped, re.IGNORECASE
    ) is not None


def extract_sql(text: str) -> str:
    """Pull a single SELECT/WITH out of model output; empty when none found."""
    fenced = _FENCE.search(text)
    candidate = fenced.group(1) if fenced else text
    candidate = _LABEL.sub("", candidate.strip())
    match = re.search(r"\b(?:select|with)\b.*$", candidate, re.IGNORECASE | re.DOTALL)
    if not match:
        return ""
    return match.group(0).strip().rstrip(";").strip()


def schema_catalog() -> str:
    """Compact table/column catalog generated from the ORM metadata."""
    lines: list[str] = []
    for table_name in sorted(name for name in Base.metadata.tables if name in ALLOWED_TABLES):
        table = Base.metadata.tables[table_name]
        note = TABLE_NOTES.get(table_name, "")
        lines.append(f"- {table_name}" + (f"（{note}）" if note else ""))
        columns = []
        for column in table.columns:
            label = f"{column.name} {column.type}"
            column_note = COLUMN_NOTES.get(column.name)
            columns.append(f"{label}【{column_note}】" if column_note else label)
        lines.append("  列：" + "，".join(columns))
    return "\n".join(lines)


def build_sql_messages(
    question: str,
    anchor: str,
    *,
    start: str | None = None,
    end: str | None = None,
) -> list[dict]:
    if start and end:
        window = f"已解析时间范围：{start} 至 {end}（问题涉及相对时间时优先采用这个区间）。"
    else:
        window = "未解析出明确时间范围；问题里的相对时间以 anchor 换算。"
    system = f"""你是鑫企点平台内部只读 SQL 生成器。把用户的问题转换成一条 PostgreSQL 查询。
硬性约束：
1. 只能输出一条 SELECT 或 WITH 查询；不要写注释、不要多条语句、不要结尾分号。
2. 只能查询下面列出的 biz 表，必须写 schema 全名（如 biz.customers）；禁止 information_schema、pg_catalog、agent.*。
3. 禁止任何写操作或 DDL（insert/update/delete/drop/alter/create 等），禁止 pg_sleep 等系统函数。
4. 数据截止日（anchor）是 {anchor}；{window}不要用 CURRENT_DATE。
5. 除非是聚合结果，否则加 LIMIT 200；不要 select *，只取回答需要的列。
6. 客户名用问题中给出的名称原样过滤；不要臆造客户、字段或数据。
7. 只输出 SQL 本身，不要解释，不要 Markdown 代码块。

可用表与列：
{schema_catalog()}"""
    user = f"用户问题：{question}\n\n请输出对应的只读 SQL。"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


async def generate_sql(
    client: ChatClient,
    question: str,
    anchor: str,
    *,
    start: str | None = None,
    end: str | None = None,
) -> tuple[str, LLMUsage]:
    """Ask the model for one read-only query; returns ('', usage) when it declines."""
    result = await client.complete(
        build_sql_messages(question, anchor, start=start, end=end),
        temperature=0.0,
    )
    return extract_sql(result.content), result.usage


__all__ = [
    "build_sql_messages",
    "extract_sql",
    "generate_sql",
    "looks_like_sql",
    "schema_catalog",
]
