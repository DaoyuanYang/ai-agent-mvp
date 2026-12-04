"""Portfolio health (red / yellow / green) with per-reason thresholds.

Thresholds follow the `portfolio-2026-08-20`口径:
- burn ratio (forecast/time): >=1.5 配额危险, >=1.2 偏快
- 30d usage trend: <=-50% 风险, <=-30% 关注
- HHI (90d product concentration): >=0.6 单产品依赖
- master agreement expiring within 90 days: 最高优先级
"""

from __future__ import annotations

from datetime import date

RED = "red"
YELLOW = "yellow"
GREEN = "green"
UNKNOWN = "unknown"


def hhi(values: list[float]) -> float | None:
    total = sum(v for v in values if v and v > 0)
    if total <= 0:
        return None
    return round(sum((v / total) ** 2 for v in values if v and v > 0), 4)


def classify_customer(
    *,
    burn_ratio: float | None,
    forecast_progress: float | None,
    trend_30d: float | None,
    hhi_90d: float | None,
    days_to_expiry: int | None,
    has_usage: bool,
) -> tuple[str, list[dict]]:
    reasons: list[dict] = []
    level = GREEN

    def raise_to(candidate: str) -> None:
        nonlocal level
        order = {GREEN: 0, YELLOW: 1, RED: 2, UNKNOWN: 0}
        if order[candidate] > order[level]:
            level = candidate

    if burn_ratio is not None and burn_ratio >= 1.5:
        raise_to(RED)
        reasons.append({"code": "burn", "level": RED, "detail": f"burn rate {burn_ratio:.2f} ≥ 1.5"})
    elif burn_ratio is not None and burn_ratio >= 1.2:
        raise_to(YELLOW)
        reasons.append({"code": "burn", "level": YELLOW, "detail": f"burn rate {burn_ratio:.2f} ≥ 1.2"})

    if forecast_progress is not None and forecast_progress >= 100:
        raise_to(RED)
        reasons.append(
            {"code": "forecast", "level": RED, "detail": f"预测进度 {forecast_progress:.0f}% ≥ 100%"}
        )
    elif forecast_progress is not None and forecast_progress >= 80:
        raise_to(YELLOW)
        reasons.append(
            {"code": "forecast", "level": YELLOW, "detail": f"预测进度 {forecast_progress:.0f}% ≥ 80%"}
        )

    if trend_30d is not None and trend_30d <= -0.5:
        raise_to(RED)
        reasons.append(
            {"code": "trend", "level": RED, "detail": f"30 天用量变化 {trend_30d * 100:.0f}% ≤ -50%"}
        )
    elif trend_30d is not None and trend_30d <= -0.3:
        raise_to(YELLOW)
        reasons.append(
            {"code": "trend", "level": YELLOW, "detail": f"30 天用量变化 {trend_30d * 100:.0f}% ≤ -30%"}
        )

    if hhi_90d is not None and hhi_90d >= 0.6:
        raise_to(YELLOW)
        reasons.append(
            {"code": "hhi", "level": YELLOW, "detail": f"产品集中度 HHI {hhi_90d:.2f} ≥ 0.6"}
        )

    if days_to_expiry is not None:
        if days_to_expiry <= 90:
            raise_to(RED)
            reasons.append(
                {"code": "expiry", "level": RED, "detail": f"主协议 {days_to_expiry} 天内到期"}
            )
        elif days_to_expiry <= 180:
            raise_to(YELLOW)
            reasons.append(
                {"code": "expiry", "level": YELLOW, "detail": f"主协议 {days_to_expiry} 天内到期"}
            )

    if not has_usage and level == GREEN:
        level = UNKNOWN
        reasons.append({"code": "no_usage", "level": UNKNOWN, "detail": "近 90 天无用量数据"})
    return level, reasons


def days_until(target: date | None, anchor: date) -> int | None:
    if target is None:
        return None
    return (target - anchor).days
