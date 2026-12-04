"""Unit tests for ingest cleaning/dedup (no database needed)."""

from datetime import date
from decimal import Decimal

from app.services.ingest import (
    clean_quota_record,
    clean_quota_summary_record,
    dedup_by_business_key,
    dedup_by_record_id,
)


def test_clean_flat_record_maps_aliases():
    row, reason, fixed = clean_quota_record(
        {
            "recordId": "r1",
            "customerName": "客户甲",
            "recordDate": "2026-07-01",
            "total": "120",
            "miaoda": 30,
            "knowledge": "5",
            "fldLYsRjHF": 60,
            "accountId": "A1",
            "scrapeTime": "2026-07-02T03:04:05Z",
        }
    )
    assert reason is None
    assert fixed == []
    assert row["record_date"] == date(2026, 7, 1)
    assert row["total"] == 120
    assert row["miaoda"] == 30
    assert row["knowledge_qa"] == 5
    assert row["aily_pro"] == 60
    assert row["account_id"] == "A1"
    assert row["scrape_time"].tzinfo is not None


def test_clean_nested_feishu_record():
    row, reason, _ = clean_quota_record(
        {
            "recordId": "r2",
            "fields": {
                "fldsJL7eSy": "客户乙",
                "fldUvaTbMP": "2026-07-02",
                "fldNhWFdnR": 10,
                "fldg5K4CSw": 4,
                "fldEgcpqXP": 6,
            },
        }
    )
    assert reason is None
    assert row["customer_name"] == "客户乙"
    assert row["total"] == 10
    assert row["miaoda"] == 4
    assert row["knowledge_qa"] == 6


def test_negative_and_junk_numbers_are_soft_fixed():
    row, reason, fixed = clean_quota_record(
        {
            "recordId": "r3",
            "customerName": "客户丙",
            "recordDate": "2026-07-03",
            "total": -5,
            "miaoda": "n/a",
        }
    )
    assert reason is None
    assert row["total"] == 0
    assert row["miaoda"] == 0
    assert "total" in fixed
    assert "miaoda" in fixed


def test_hard_validation_rejects():
    assert clean_quota_record({"customerName": "x", "recordDate": "2026-07-01"})[1] == "empty recordId"
    assert (
        clean_quota_record({"recordId": "r", "recordDate": "2026-07-01"})[1]
        == "empty customerName"
    )
    row, reason, _ = clean_quota_record(
        {"recordId": "r", "customerName": "x", "recordDate": "2026-13-01"}
    )
    assert row is None and reason.startswith("invalid recordDate")


def _row(record_id: str, name: str = "客户甲", day: int = 1, **values) -> dict:
    base = {
        "record_id": record_id,
        "customer_name": name,
        "record_date": date(2026, 7, day),
        "total": 0,
        "miaoda": 0,
    }
    base.update(values)
    return base


def test_dedup_by_record_id_last_and_sum():
    rows = [_row("a", miaoda=1), _row("a", miaoda=2), _row("b", miaoda=5)]
    kept, dup = dedup_by_record_id(rows, "last")
    assert dup == 1
    assert [r["record_id"] for r in kept] == ["a", "b"]
    assert kept[0]["miaoda"] == 2

    kept_sum, _ = dedup_by_record_id(rows, "sum")
    assert kept_sum[0]["miaoda"] == 3


def test_dedup_by_business_key_keeps_first_record_id():
    rows = [_row("a", day=1, miaoda=1), _row("b", day=1, miaoda=2)]
    kept, dup = dedup_by_business_key(rows, "last")
    assert dup == 1
    assert len(kept) == 1
    assert kept[0]["record_id"] == "a"
    assert kept[0]["miaoda"] == 2


def test_clean_summary_keeps_decimal_precision():
    row, reason = clean_quota_summary_record(
        {
            "recordId": "s1",
            "customerName": "客户甲",
            "scrapeTime": "2026-07-08T23:58:46Z",
            "aiGeneralTotalQuota": "100000",
            "aiGeneralTimeProgress": "36.99",
            "aiGeneralForecastProgress": 492.8,
            "aiGeneralQuotaRemainingDays": 12.7,
            "aiGeneralServiceStartDate": "2025-12-01",
        }
    )
    assert reason is None
    assert row["ai_general_total_quota"] == Decimal("100000")
    assert row["ai_general_time_progress"] == Decimal("36.99")
    assert row["ai_general_forecast_progress"] == Decimal("492.8")
    assert row["ai_general_quota_remaining_days"] == 12
    assert row["ai_general_service_start_date"] == date(2025, 12, 1)


def test_clean_summary_rejects_and_nullifies():
    assert clean_quota_summary_record({"customerName": "x"})[1].startswith("recordId")
    assert clean_quota_summary_record({"recordId": "s2"})[1] == "empty customerName"
    row, reason = clean_quota_summary_record(
        {"recordId": "s3", "customerName": "客户乙", "aiGeneralTimeProgress": "无限"}
    )
    assert reason is None
    assert row["ai_general_time_progress"] is None
