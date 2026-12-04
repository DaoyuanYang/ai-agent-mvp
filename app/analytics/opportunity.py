"""Opportunity sizing: L1 renewal protection / L2 quota expansion / L3 cross-sell.

Ported shape of `01_clients/_batch_opportunity_2026Q3/商机测算.md`. Every tier
returns its inputs so the number can be recomputed by hand. L3 needs an
industry-SKU matrix that is not wired yet, so it reports 0 with a reason
instead of inventing penetration numbers.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class OpportunityResult:
    customer: str
    conservative: float
    neutral: float
    aggressive: float
    tiers: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


_ACTIVE_TICKET_STATES = ("服务中",)
_HANDOVER_STATES = ("交接", "交接中")


def l1_renewal(service_arr: float, statuses: list[str]) -> tuple[float, dict]:
    status = "服务中"
    for candidate in _HANDOVER_STATES:
        if any(candidate in s for s in statuses):
            status = "交接中"
            break
    coefficient = 0.5 if status == "交接中" else 0.9
    value = round(service_arr * coefficient, 0)
    return value, {
        "tier": "L1",
        "name": "存量保盘",
        "serviceArr": round(service_arr, 0),
        "status": status,
        "coefficient": coefficient,
        "value": value,
        "formula": "服务单 ARR × 续约系数（服务中 0.9 / 交接中 0.5）",
    }


def l2_expansion(
    package_arr: float,
    forecast_progress: float | None,
    time_progress: float | None,
    quota_remaining_days: int | None,
) -> tuple[float, dict]:
    if not package_arr or forecast_progress is None or not time_progress or time_progress <= 0:
        return 0.0, {
            "tier": "L2",
            "name": "配额扩容",
            "value": 0,
            "formula": "AI 通包 ARR × (forecast/time − 1) × 紧迫度",
            "reason": "缺少通包 ARR 或配额进度数据",
        }
    ratio = forecast_progress / time_progress
    if ratio <= 1:
        return 0.0, {
            "tier": "L2",
            "name": "配额扩容",
            "value": 0,
            "ratio": round(ratio, 3),
            "formula": "AI 通包 ARR × (forecast/time − 1) × 紧迫度",
            "reason": "用量未超过时间进度，暂无扩容缺口",
        }
    urgency = (
        1.5
        if quota_remaining_days is not None and quota_remaining_days < 30
        else 1.2
        if quota_remaining_days is not None and quota_remaining_days < 60
        else 1.0
        if quota_remaining_days is not None and quota_remaining_days < 90
        else 0.8
    )
    raw = package_arr * (ratio - 1) * urgency
    cap = package_arr * 0.3
    value = round(min(raw, cap), 0)
    return value, {
        "tier": "L2",
        "name": "配额扩容",
        "packageArr": round(package_arr, 0),
        "forecastProgress": round(forecast_progress, 2),
        "timeProgress": round(time_progress, 2),
        "ratio": round(ratio, 3),
        "urgency": urgency,
        "rawValue": round(raw, 0),
        "cap": round(cap, 0),
        "value": value,
        "quotaRemainingDays": quota_remaining_days,
        "formula": "AI 通包 ARR × (forecast/time − 1) × 紧迫度，上限 = 通包 ARR × 30%",
    }


def score(
    customer: str,
    *,
    service_arr: float,
    ticket_statuses: list[str],
    package_arr: float | None,
    forecast_progress: float | None,
    time_progress: float | None,
    quota_remaining_days: int | None,
) -> OpportunityResult:
    l1_value, l1 = l1_renewal(service_arr or 0.0, ticket_statuses)
    l2_value, l2 = l2_expansion(
        package_arr or 0.0, forecast_progress, time_progress, quota_remaining_days
    )
    l3 = {
        "tier": "L3",
        "name": "行业 cross-sell",
        "value": 0,
        "formula": "行业 SKU 矩阵 × 渗透率（30/50/70%）",
        "reason": "行业 SKU 矩阵尚未配置，L3 暂不计入",
    }
    return OpportunityResult(
        customer=customer,
        conservative=l1_value,
        neutral=l1_value + l2_value,
        aggressive=l1_value + l2_value + l3["value"],
        tiers=[l1, l2, l3],
        notes=[
            "保守 = L1；中性 = L1 + L2；激进 = L1 + L2 + L3",
            "AI 通包 ARR 暂以客户画像有效 ARR 作为代理字段",
        ],
    )
