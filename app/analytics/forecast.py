"""Lightweight usage forecasting (no statsmodels dependency).

Method: weekday-adjusted level/slope (28-day linear fit, clipped) with an
80% band from residual std. Sparse series fall back to a 14-day moving average
and are labelled low confidence. The output always carries method + basis so a
number in the UI can be traced and recomputed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

CONFIDENCE_HIGH = "high"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_LOW = "low"


@dataclass
class SeriesPoint:
    day: date
    value: float


def _fill_daily(points: list[SeriesPoint], start: date, end: date) -> list[SeriesPoint]:
    by_day = {point.day: point.value for point in points}
    filled: list[SeriesPoint] = []
    cursor = start
    while cursor <= end:
        filled.append(SeriesPoint(cursor, float(by_day.get(cursor, 0.0))))
        cursor += timedelta(days=1)
    return filled


def _linear_slope(values: list[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    mean_x = (n - 1) / 2
    mean_y = sum(values) / n
    numerator = sum((index - mean_x) * (value - mean_y) for index, value in enumerate(values))
    denominator = sum((index - mean_x) ** 2 for index in range(n)) or 1.0
    return numerator / denominator


def forecast(
    points: list[SeriesPoint],
    *,
    anchor: date,
    horizon_days: int,
    window_days: int = 28,
) -> dict:
    horizon_days = max(1, min(horizon_days, 180))
    start = anchor - timedelta(days=window_days - 1)
    series = _fill_daily([p for p in points if p.day >= start], start, anchor)
    values = [point.value for point in series]
    nonzero = [value for value in values if value > 0]

    if len(nonzero) < 7:
        recent = values[-14:] or values
        level = sum(recent) / len(recent) if recent else 0.0
        weekday_factor = [1.0] * 7
        confidence = CONFIDENCE_LOW
        slope = 0.0
        method = "moving_average_14d"
    else:
        level = sum(values) / len(values)
        slope = _linear_slope(values)
        # Cap trend to avoid a single spike extrapolating into absurdity.
        slope = max(-0.05 * level, min(0.05 * level, slope))
        weekday_sums = [0.0] * 7
        weekday_counts = [0] * 7
        for point in series:
            weekday_sums[point.day.weekday()] += point.value
            weekday_counts[point.day.weekday()] += 1
        factor_base = level or 1.0
        weekday_factor = [
            max(0.4, min(1.8, (weekday_sums[i] / weekday_counts[i]) / factor_base))
            if weekday_counts[i]
            else 1.0
            for i in range(7)
        ]
        confidence = CONFIDENCE_HIGH if len(nonzero) >= 18 else CONFIDENCE_MEDIUM
        method = "weekday_adjusted_linear"

    residuals = []
    for index, point in enumerate(series):
        fitted = (level + slope * (index - (len(series) - 1) / 2)) * weekday_factor[point.day.weekday()]
        residuals.append(point.value - fitted)
    sigma = math.sqrt(sum(r * r for r in residuals) / len(residuals)) if residuals else 0.0

    out_points = []
    total = 0.0
    for offset in range(1, horizon_days + 1):
        day = anchor + timedelta(days=offset)
        fitted = (level + slope * offset) * weekday_factor[day.weekday()]
        fitted = max(0.0, fitted)
        total += fitted
        band = 1.28 * sigma * math.sqrt(offset / 7) if offset > 7 else 1.28 * sigma
        out_points.append(
            {
                "date": day.isoformat(),
                "value": round(fitted, 1),
                "lower": round(max(0.0, fitted - band), 1),
                "upper": round(fitted + band, 1),
            }
        )

    return {
        "horizonDays": horizon_days,
        "points": out_points,
        "total": round(total, 1),
        "confidence": confidence,
        "method": method,
        "basis": {
            "windowDays": window_days,
            "anchor": anchor.isoformat(),
            "level": round(level, 2),
            "dailySlope": round(slope, 3),
            "nonZeroDays": len(nonzero),
            "residualStd": round(sigma, 2),
        },
    }
