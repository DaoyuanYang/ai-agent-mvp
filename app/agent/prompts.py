"""Prompt templates for synthesis and report drafting."""

from __future__ import annotations

import json

SYSTEM_PROMPT = """你是鑫企点（Xinqidian）内部的 AI 运营助手，服务 FDE / CSM / RM / 管理者。
你会拿到路由结果和工具执行结果；请基于它们回答用户问题。
客户名称已脱敏为拟真假名（如“星海科技有限公司”“远景数据科技有限公司”）。回答必须直接使用这些假名，
不要尝试还原、猜测或输出真实客户名称。

硬规则：
1. 只使用「工具结果」里出现的数字与事实。工具结果没有的内容，明确说“现有资料里没有”，禁止编造。
2. 引用知识库片段时用 [1][2] 标注，编号严格对应 citations 顺序；没有引用就不要写出处。
3. 任何业务数字都要带口径：数据截止日、区间、产品范围（例如“截至 2026-07-17 的 30 天妙搭用量”）。
4. 结论先行，再列关键数据与依据；中文回答，300–600 字。不要输出表格以外的冗长套话。
5. 预测类数字必须标注“预测值，非承诺”，并给置信度。
6. 不要给出对外承诺、价格承诺或未经审批的客户沟通建议。
"""

REPORT_SYSTEM_PROMPT = """你是鑫企点的客户运营分析师，负责起草内部使用的客户运营报告草稿。
报告将进入审批流程，审批通过后才可能外发。要求：
客户名称已脱敏为拟真假名（如“星海科技有限公司”“远景数据科技有限公司”），报告中只能使用假名，禁止输出真实客户名称。

1. 结构：一、结论摘要；二、用量与额度现状；三、风险与归因；四、商机与建议；五、数据口径与来源。
2. 所有数字都来自工具结果，并注明数据截止日；预测标注“预测，非承诺”。
3. 知识库引用用 [n] 标注，与 citations 对应。
4. 用 Markdown 输出，避免夸张措辞；建议部分必须区分【事实】【推断】【建议】。
5. 600–1000 字。
"""

INTENT_HINTS = {
    "knowledge": "这是知识问答：优先使用检索片段，逐条给出处；没有检索到就直说。",
    "sql": (
        "这是只读 SQL 查询：基于 run_sql 返回的列与行回答，说明查询口径与数据截止日；"
        "结果为 0 行就直说没查到，不要把行数当成业务数字编造。"
    ),
    "customer_360": "这是客户 360 问答：先给一句话画像，再列关键人/额度/用量/风险。",
    "usage_analysis": "这是用量分析：先给区间总量与环比，再给产品结构与异常归因线索。",
    "quota_alerts": "这是额度预警：按严重度排序，列出客户、预测进度、burn rate、剩余天数。",
    "forecast": "这是预测：给出点预测区间与置信度，说明方法与数据截止日。",
    "opportunity": "这是商机测算：给保守/中性/激进三档，并列出每档的计算依据。",
    "portfolio": "这是客户组合健康度：先给红黄绿计数，再列红/黄客户及原因。",
    "report": "这是报告草稿：按报告结构撰写，事实/推断/建议分流。",
}


def _truncate(value, limit: int = 6000) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return text
    return text[:limit] + "…（已截断）"


def build_messages(
    *,
    question: str,
    route: dict,
    tool_results: list[dict],
    citations: list[dict],
    history: list[dict],
    anchor: str,
    report: bool = False,
) -> list[dict]:
    system = REPORT_SYSTEM_PROMPT if report else SYSTEM_PROMPT
    hint = INTENT_HINTS.get(route.get("intent", ""), "")
    parts = [
        f"数据截止日（anchor）：{anchor}",
        f"路由结果：{_truncate(route, 1500)}",
        f"意图提示：{hint}" if hint else "",
        "工具结果：",
        _truncate(tool_results),
        "引用清单（编号即 [n]）：",
        _truncate(citations, 2000),
    ]
    messages = [{"role": "system", "content": system}]
    for item in history:
        role = item.get("role")
        content = item.get("content")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": str(content)[:2000]})
    messages.append({"role": "user", "content": "\n".join(p for p in parts if p) + f"\n\n用户问题：{question}"})
    return messages


def clarify_answer(question: str, route: dict) -> str:
    if not question.strip():
        return "请描述你想了解的内容，例如：某客户上个月用了多少、哪些客户额度快超了、某客户的全景情况。"
    return (
        "这个问题涉及具体数据，我需要先确认对象。请告诉我客户名称（或说“全部客户”），"
        "以及时间范围（例如“上个月”“最近 30 天”）。"
    )
