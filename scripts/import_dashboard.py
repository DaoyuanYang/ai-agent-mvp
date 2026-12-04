"""Seed `biz` schema from the 2026-07-17 production dashboard snapshot.

Usage:
    uv run python -m scripts.import_dashboard --source <snapshot_dir>
    uv run python -m scripts.import_dashboard --source <dir> --dry-run
    uv run python -m scripts.import_dashboard --source <dir> --no-truncate

The importer runs in a single transaction: clean -> dedup -> load -> verify,
then writes a reconciliation report to `biz.import_runs`. A failed hard check
aborts the transaction.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, insert, select, text

from app.db.models.biz import (
    Customer,
    CustomerAiQuota,
    CustomerAiQuotaSummary,
    CustomerAssignment,
    CustomerContact,
    CustomerProfile,
    CustomerQuotaEntitlement,
    CustomerServiceTicket,
    ImportRun,
)
from app.db.session import dispose_engine, get_engine

# ---------------------------------------------------------------- conversions


def s(v: Any) -> str | None:
    if v is None:
        return None
    v = str(v).strip()
    return v or None


def i(v: Any) -> int | None:
    v = s(v)
    if v is None:
        return None
    return int(float(v))


def num(v: Any) -> float | None:
    v = s(v)
    if v is None:
        return None
    return float(v)


def b(v: Any) -> bool | None:
    v = s(v)
    if v is None:
        return None
    return v.lower() in ("true", "1", "yes", "是")


def d(v: Any) -> date | None:
    v = s(v)
    if v is None:
        return None
    try:
        return date.fromisoformat(v[:10])
    except ValueError:
        return None


def ts(v: Any) -> datetime | None:
    v = s(v)
    if v is None:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


def js(v: Any) -> Any:
    v = s(v)
    if v is None:
        return None
    try:
        return json.loads(v)
    except json.JSONDecodeError:
        return None


def pg_array(v: Any) -> list[str]:
    v = s(v)
    if not v or v in ("{}", "[]"):
        return []
    if v.startswith("{"):
        v = v[1:-1]
    return [x.strip().strip('"') for x in v.split(",") if x.strip()]


# ---------------------------------------------------------------- source rows

QUOTA_PRODUCT_MAP = {
    "多维表格 AI": "bitable_ai",
    "妙搭": "miaoda",
    "文档 AI 速览": "doc_ai_summary",
    "智能纪要": "smart_minutes",
    "知识问答": "knowledge_qa",
    "飞书 OpenClaw": "feishu_openclaw",
    "飞书 aPaaS": "feishu_apaas",
    "飞书 aily 专业版": "aily_pro",
    "飞书 aily 专用额度": "aily_dedicated",
    "飞书 aily 应用": "aily_app",
    "飞书 aily 智能伙伴": "aily_companion",
    "飞书 aily 智能体": "aily_agent",
    "飞书项目 AI": "feishu_project_ai",
}


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def dedup(rows: list[dict], key_fn, time_key: str | None) -> list[dict]:
    """Keep one row per key, preferring the latest timestamp."""
    best: dict[Any, dict] = {}
    for r in rows:
        k = key_fn(r)
        if k is None:
            continue
        cur = best.get(k)
        if cur is None or (time_key and (s(r.get(time_key)) or "") >= (s(cur.get(time_key)) or "")):
            best[k] = r
    return list(best.values())


def clean_quota(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        rec = {
            "record_id": s(r["record_id"]),
            "customer_name": s(r["customer_name"]),
            "record_date": d(r["record_date"]),
            "total": i(r["total"]),
            "account_id": s(r["account_id"]),
            "main_tenant": s(r["main_tenant"]),
            "view_source": s(r["view_source"]),
            "data_source": s(r["data_source"]),
            "data_incomplete": b(r["data_incomplete"]),
            "scrape_batch": s(r["scrape_batch"]),
            "scrape_time": ts(r["scrape_time"]),
            "synced_at": ts(r["synced_at"]),
        }
        for zh, en in QUOTA_PRODUCT_MAP.items():
            rec[en] = i(r.get(zh))
        out.append(rec)
    return out


def clean_customers(rows: list[dict]) -> list[dict]:
    return [
        {
            "record_id": s(r["record_id"]),
            "customer_name": s(r["customer_name"]),
            "account_id": s(r["account_id"]),
            "main_tenant": s(r["main_tenant"]),
            "view_source": s(r["view_source"]),
            "last_30d_consumption": i(r["last_30d_consumption"]),
            "detail_accessible": b(r["detail_accessible"]),
            "ai_usage_link": js(r["ai_usage_link"]),
            "extra": js(r["extra"]),
            "aliases": pg_array(r["aliases"]),
            "raw": r,
        }
        for r in rows
        if s(r["customer_name"])
    ]


def clean_profile(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        rec = {
            "record_id": s(r["record_id"]),
            "customer_name": s(r["customer_name"]),
            "customer_nick_name": s(r["customer_nick_name"]),
            "customer_status": s(r["customer_status"]),
            "customer_level": s(r["customer_level"]),
            "target_customer_type": s(r["target_customer_type"]),
            "customer_archive": s(r["customer_archive"]),
            "employee_range": s(r["employee_range"]),
            "country": s(r["country"]),
            "province": s(r["province"]),
            "city": s(r["city"]),
            "industry_l1": s(r["industry_l1"]),
            "industry_l2": s(r["industry_l2"]),
            "industry_l3": s(r["industry_l3"]),
            "industry_l4": s(r["industry_l4"]),
            "effective_arr_cny": num(r["effective_arr_cny"]),
            "csm_owner": s(r["csm_owner"]),
            "csm_level": s(r["csm_level"]),
            "usage_depth": s(r["usage_depth"]),
            "risk_type": s(r["risk_type"]),
            "risk_event": s(r["risk_event"]),
            "exec_connection": s(r["exec_connection"]),
            "cto_connection": s(r["cto_connection"]),
            "exec_awareness": s(r["exec_awareness"]),
            "opportunity_count": i(r["opportunity_count"]),
            "opportunity_new_count": i(r["opportunity_new_count"]),
            "opportunity_renewal_count": i(r["opportunity_renewal_count"]),
            "opportunity_expansion_count": i(r["opportunity_expansion_count"]),
            "opportunity_lost_count": i(r["opportunity_lost_count"]),
            "opportunity_won_arr_total": num(r["opportunity_won_arr_total"]),
            "opportunity_total_sales_cny": num(r["opportunity_total_sales_cny"]),
            "latest_opp_close_date": d(r["latest_opp_close_date"]),
            "master_agreement_no": s(r["master_agreement_no"]),
            "master_agreement_type": s(r["master_agreement_type"]),
            "master_agreement_status": s(r["master_agreement_status"]),
            "master_agreement_effective_date": d(r["master_agreement_effective_date"]),
            "master_agreement_expiry_date": d(r["master_agreement_expiry_date"]),
            "contact_count": i(r["contact_count"]),
            "kdm_count": i(r["kdm_count"]),
            "cycle_ai_consume_amount_cny": num(r["cycle_ai_consume_amount_cny"]),
            "cycle_daily_ai_arpu": num(r["cycle_daily_ai_arpu"]),
            "cycle_daily_active_users": i(r["cycle_daily_active_users"]),
            "view_source": s(r["view_source"]),
            "scrape_batch": s(r["scrape_batch"]),
            "scrape_time": ts(r["scrape_time"]),
            "synced_at": ts(r["synced_at"]),
            "raw": r,
        }
        out.append(rec)
    return out


def clean_summary(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        out.append(
            {
                "record_id": s(r["record_id"]),
                "customer_name": s(r["customer_name"]),
                "account_id": s(r["account_id"]),
                "main_tenant": s(r["main_tenant"]),
                "view_source": s(r["view_source"]),
                "data_source": s(r["data_source"]),
                "scrape_batch": s(r["scrape_batch"]),
                "scrape_time": ts(r["scrape_time"]),
                "synced_at": ts(r["synced_at"]),
                "ai_general_total_quota": num(r["ai_general_total_quota"]),
                "ai_general_service_start_date": d(r["ai_general_service_start_date"]),
                "ai_general_service_end_date": d(r["ai_general_service_end_date"]),
                "ai_general_time_progress": num(r["ai_general_time_progress"]),
                "ai_general_forecast_progress": num(r["ai_general_forecast_progress"]),
                "ai_general_quota_remaining_days": i(r["ai_general_quota_remaining_days"]),
                "ai_general_actual_remaining_days": i(r["ai_general_actual_remaining_days"]),
                "aily_special_total_quota": num(r["aily_special_total_quota"]),
                "aily_special_time_progress": num(r["aily_special_time_progress"]),
                "aily_special_forecast_progress": num(r["aily_special_forecast_progress"]),
                "aily_special_service_start_date": d(r["aily_special_service_start_date"]),
                "aily_special_service_end_date": d(r["aily_special_service_end_date"]),
                "raw": r,
            }
        )
    return out


ENTITLEMENT_PAIRS = [
    ("total_storage", "total_storage_limit_gb", "total_storage_used_gb"),
    ("vc_meeting", "vc_meeting_limit_min", "vc_meeting_used_min"),
    ("bitable_automation", "bitable_automation_limit", "bitable_automation_used"),
    ("doc_parse", "doc_parse_limit_per_month", "doc_parse_used"),
    ("pstn", "pstn_limit_min", "pstn_used_min"),
    ("buzz", "buzz_limit", "buzz_used"),
    ("max_meeting_duration", "max_meeting_duration_limit_min", "max_meeting_duration_used_min"),
    ("max_meeting_participants", "max_meeting_participants_limit", "max_meeting_participants_used"),
    ("helpdesk", "helpdesk_limit", "helpdesk_used"),
    ("group_member", "group_member_limit", "group_member_used"),
    ("openapi_call", "openapi_call_limit", "openapi_call_used"),
    ("anycross", "anycross_limit", "anycross_used"),
]


def clean_entitlement(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        rec = {
            "record_id": s(r["record_id"]),
            "customer_name": s(r["customer_name"]),
            "account_id": s(r["account_id"]),
            "main_tenant": s(r["main_tenant"]),
            "view_source": s(r["view_source"]),
            "data_source": s(r["data_source"]),
            "scrape_batch": s(r["scrape_batch"]),
            "scrape_time": ts(r["scrape_time"]),
            "synced_at": ts(r["synced_at"]),
            "raw": r,
        }
        for _, limit_key, used_key in ENTITLEMENT_PAIRS:
            rec[limit_key] = num(r.get(limit_key))
            rec[used_key] = num(r.get(used_key))
        out.append(rec)
    return out


def clean_contact(rows: list[dict]) -> list[dict]:
    return [
        {
            "record_id": s(r["record_id"]),
            "customer_name": s(r["customer_name"]),
            "contact_name": s(r["contact_name"]),
            "phone": s(r["phone"]),
            "email": s(r["email"]),
            "kdm": b(r["kdm"]),
            "role_label": s(r["role_label"]),
            "position": s(r["position"]),
            "department": s(r["department"]),
            "account_id": s(r["account_id"]),
            "scrape_batch": s(r["scrape_batch"]),
            "scrape_time": ts(r["scrape_time"]),
            "synced_at": ts(r["synced_at"]),
            "raw": r,
        }
        for r in rows
    ]


def clean_ticket(rows: list[dict]) -> list[dict]:
    return [
        {
            "record_id": s(r["record_id"]),
            "customer_name": s(r["customer_name"]),
            "service_ticket_no": s(r["service_ticket_no"]),
            "service_tenant": s(r["service_tenant"]),
            "service_product_line": s(r["service_product_line"]),
            "service_status": s(r["service_status"]),
            "csm_owner": s(r["csm_owner"]),
            "service_product_arr_cny": num(r["service_product_arr_cny"]),
            "service_risk": s(r["service_risk"]),
            "business_risk": s(r["business_risk"]),
            "account_id": s(r["account_id"]),
            "scrape_batch": s(r["scrape_batch"]),
            "scrape_time": ts(r["scrape_time"]),
            "synced_at": ts(r["synced_at"]),
            "raw": r,
        }
        for r in rows
    ]


def clean_assignment(rows: list[dict]) -> list[dict]:
    return [
        {
            "record_id": s(r["record_id"]),
            "customer_name": s(r["customer_name"]),
            "fde_open_id": s(r["fde_open_id"]),
            "fde_name": s(r["fde_name"]),
            "fde_b_open_id": s(r["fde_b_open_id"]),
            "fde_b_name": s(r["fde_b_name"]),
            "csm_name": s(r["csm_name"]),
            "rm_name": s(r["rm_name"]),
            "group_name": s(r["group"]),
            "synced_at": ts(r["synced_at"]),
            "raw": r,
        }
        for r in rows
    ]


# ---------------------------------------------------------------- data bundle

MOCK_NAME = re.compile(r"^(客户[A-Z0-9]+|test|mock|demo|测试)", re.IGNORECASE)


@dataclass
class Bundle:
    customers: list[dict] = field(default_factory=list)
    quota: list[dict] = field(default_factory=list)
    summary: list[dict] = field(default_factory=list)
    entitlement: list[dict] = field(default_factory=list)
    profile: list[dict] = field(default_factory=list)
    contact: list[dict] = field(default_factory=list)
    ticket: list[dict] = field(default_factory=list)
    assignment: list[dict] = field(default_factory=list)

    def child_tables(self) -> list[tuple[Any, list[dict]]]:
        return [
            (CustomerAiQuota, self.quota),
            (CustomerAiQuotaSummary, self.summary),
            (CustomerQuotaEntitlement, self.entitlement),
            (CustomerProfile, self.profile),
            (CustomerContact, self.contact),
            (CustomerServiceTicket, self.ticket),
            (CustomerAssignment, self.assignment),
        ]


def load_bundle(source: Path) -> Bundle:
    raw_quota = read_csv(source / "customer_ai_quota.csv")
    quota = clean_quota(raw_quota)
    quota = dedup(quota, key_fn=lambda r: r["record_id"], time_key="synced_at")
    quota = dedup(
        quota, key_fn=lambda r: (r["customer_name"], r["record_date"]), time_key="scrape_time"
    )
    quota = [r for r in quota if r["record_id"] and r["customer_name"] and r["record_date"]]

    def small(name: str, cleaner) -> list[dict]:
        rows = cleaner(read_csv(source / name))
        return dedup(rows, key_fn=lambda r: r["record_id"], time_key="synced_at")

    return Bundle(
        customers=clean_customers(read_csv(source / "customers.csv")),
        quota=quota,
        summary=small("customer_ai_quota_summary.csv", clean_summary),
        entitlement=small("customer_quota_entitlement.csv", clean_entitlement),
        profile=small("customer_profile.csv", clean_profile),
        contact=small("customer_contact.csv", clean_contact),
        ticket=small("customer_service_ticket.csv", clean_ticket),
        assignment=small("customer_assignments.csv", clean_assignment),
    )


def reconcile_products(quota: list[dict]) -> dict:
    mismatched = 0
    for r in quota:
        parts = sum(r[col] or 0 for col in CustomerAiQuota.PRODUCT_COLUMNS)
        total = r["total"] or 0
        if total and abs(parts - total) / total > 0.05:
            mismatched += 1
    return {"rows": len(quota), "mismatched_gt5pct": mismatched}


def preflight(bundle: Bundle) -> dict:
    names = {c["customer_name"] for c in bundle.customers}
    referenced = set()
    for _, rows in bundle.child_tables():
        referenced.update(r["customer_name"] for r in rows if r.get("customer_name"))
    orphans = sorted(referenced - names)
    mocks = sorted(n for n in names if MOCK_NAME.match(n))
    max_date = max((r["record_date"] for r in bundle.quota), default=None)
    return {
        "customers": len(bundle.customers),
        "orphan_customers": orphans,
        "mock_names": mocks,
        "quota_rows": len(bundle.quota),
        "quota_total": sum(r["total"] or 0 for r in bundle.quota),
        "quota_max_date": max_date.isoformat() if max_date else None,
        "product_reconcile": reconcile_products(bundle.quota),
    }


# ---------------------------------------------------------------- database load

CHILD_TABLES = [
    "customer_ai_quota",
    "customer_ai_quota_summary",
    "customer_quota_entitlement",
    "customer_profile",
    "customer_contact",
    "customer_service_ticket",
    "customer_assignments",
]


async def insert_batches(conn, model, rows: list[dict], batch_size: int) -> None:
    for start in range(0, len(rows), batch_size):
        await conn.execute(insert(model), rows[start : start + batch_size])


async def load(bundle: Bundle, truncate: bool, batch_size: int) -> dict:
    engine = get_engine()
    counts: dict[str, int] = {}
    async with engine.begin() as conn:
        if truncate:
            await conn.execute(
                text(
                    "TRUNCATE TABLE "
                    + ", ".join(f"biz.{t}" for t in CHILD_TABLES)
                    + ", biz.customers CASCADE"
                )
            )

        await insert_batches(conn, Customer, bundle.customers, batch_size)
        name_to_id = dict(
            (row.customer_name, row.id)
            for row in (
                await conn.execute(select(Customer.customer_name, Customer.id))
            ).all()
        )

        placeholders = []
        for name in sorted(
            {r["customer_name"] for _, rows in bundle.child_tables() for r in rows}
            - set(name_to_id)
        ):
            placeholders.append({"customer_name": name, "raw": {"needs_review": True}})
        if placeholders:
            await conn.execute(insert(Customer), placeholders)
            name_to_id = dict(
                (row.customer_name, row.id)
                for row in (
                    await conn.execute(select(Customer.customer_name, Customer.id))
                ).all()
            )

        for model, rows in bundle.child_tables():
            for r in rows:
                r["customer_id"] = name_to_id.get(r.get("customer_name"))
            await insert_batches(conn, model, rows, batch_size)
            counts[model.__tablename__] = len(rows)

        counts["customers"] = len(bundle.customers) + len(placeholders)

        db_quota_total = (
            await conn.execute(select(func.coalesce(func.sum(CustomerAiQuota.total), 0)))
        ).scalar_one()
        db_max_date = (
            await conn.execute(select(func.max(CustomerAiQuota.record_date)))
        ).scalar_one()

        checks = {
            "customer_count": counts["customers"],
            "quota_rows": counts["customer_ai_quota"],
            "quota_total": int(db_quota_total),
            "quota_max_date": db_max_date.isoformat() if db_max_date else None,
            "placeholders_created": len(placeholders),
            "truncated": truncate,
        }
        run_id = (
            await conn.execute(
                insert(ImportRun)
                .values(
                    source="snapshot:2026-07-17",
                    status="success",
                    finished_at=func.now(),
                    counts=counts,
                    checks=checks,
                )
                .returning(ImportRun.id)
            )
        ).scalar_one()
        checks["import_run_id"] = str(run_id)
    return checks


# ---------------------------------------------------------------- verification


def verify(expected: dict, actual: dict) -> list[str]:
    errors = []
    if expected["mock_names"]:
        errors.append(f"mock customer names present: {expected['mock_names'][:5]}")
    if actual["quota_rows"] != expected["quota_rows"]:
        errors.append(f"quota rows {actual['quota_rows']} != {expected['quota_rows']}")
    if actual["quota_total"] != expected["quota_total"]:
        errors.append(f"quota total {actual['quota_total']} != {expected['quota_total']}")
    if actual["customer_count"] < expected["customers"]:
        errors.append("customer count lost rows")
    return errors


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true", help="clean + reconcile only")
    parser.add_argument("--no-truncate", action="store_true", help="append instead of reload")
    parser.add_argument("--batch-size", type=int, default=2000)
    args = parser.parse_args()

    if not (args.source / "customer_ai_quota.csv").exists():
        print(f"missing snapshot files under {args.source}", file=sys.stderr)
        return 2

    bundle = load_bundle(args.source)
    expected = preflight(bundle)
    print(json.dumps(expected, ensure_ascii=False, indent=2, default=str))

    if args.dry_run:
        return 0

    actual = await load(bundle, truncate=not args.no_truncate, batch_size=args.batch_size)
    print(json.dumps(actual, ensure_ascii=False, indent=2, default=str))

    errors = verify(expected, actual)
    await dispose_engine()
    if errors:
        print("\nHARD CHECK FAILED:\n" + "\n".join(f"- {e}" for e in errors), file=sys.stderr)
        return 1
    print("\nimport ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
