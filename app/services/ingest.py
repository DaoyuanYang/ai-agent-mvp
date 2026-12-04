"""Ingest (write path) for dashboard business data.

Ported from the legacy `ingest` module so the C360 scraper can keep the same
request contract: clean → in-batch dedup by recordId → dedup by business key
→ transactional upsert. Counters in the response match the legacy fields.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

import structlog
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.biz import (
    Customer,
    CustomerAiQuota,
    CustomerAiQuotaSummary,
    CustomerAssignment,
)

log = structlog.get_logger(__name__)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NUMERIC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")

NUMERIC_COLUMNS = ("total", *CustomerAiQuota.PRODUCT_COLUMNS)

# Feishu field ids / Chinese display names per DB column (legacy compatibility).
PRODUCT_ALIASES: dict[str, tuple[str, ...]] = {
    "doc_ai_summary": ("fldzgVPuhJ", "文档 AI 速览"),
    "feishu_apaas": ("fldyggrhoW", "飞书 aPaaS"),
    "miaoda": ("fldg5K4CSw", "妙搭"),
    "aily_agent": ("fld6u3GcpN", "飞书 aily 智能体"),
    "knowledge_qa": ("fldEgcpqXP", "知识问答", "knowledge"),
    "feishu_openclaw": ("fld2E00EO5", "飞书 OpenClaw"),
    "smart_minutes": ("fldXRhRz1h", "智能纪要"),
    "aily_dedicated": ("fld1914Oiu", "飞书 aily 专用额度"),
    "aily_app": ("fldTU71olN", "飞书 aily 应用"),
    "aily_companion": ("fldo9bvHTA", "飞书 aily 智能伙伴"),
    "bitable_ai": ("fldm5RingY", "多维表格 AI"),
    "aily_pro": ("fldLYsRjHF", "飞书 aily 专业版"),
    "feishu_project_ai": ("feiShuXiangMuAI", "飞书项目 AI"),
}

CUSTOMER_KEYS = ("customerName", "customer_name", "fldsJL7eSy", "客户名称")
DATE_KEYS = ("recordDate", "record_date", "fldUvaTbMP", "日期")
TOTAL_KEYS = ("total", "fldNhWFdnR", "总量")

META_KEYS: dict[str, tuple[str, ...]] = {
    "account_id": ("accountId", "account_id"),
    "main_tenant": ("mainTenant", "main_tenant"),
    "view_source": ("viewSource", "view_source"),
    "data_source": ("dataSource", "data_source"),
    "scrape_batch": ("scrapeBatch", "scrape_batch"),
    "scrape_time": ("scrapeTime", "scrape_time"),
}

QUOTA_UPDATE_COLUMNS = (
    "customer_id",
    "customer_name",
    "record_date",
    "total",
    *CustomerAiQuota.PRODUCT_COLUMNS,
    "account_id",
    "main_tenant",
    "view_source",
    "data_source",
    "scrape_batch",
    "scrape_time",
    "synced_at",
)

SUMMARY_UPDATE_COLUMNS = (
    "customer_id",
    "customer_name",
    "ai_general_total_quota",
    "ai_general_service_start_date",
    "ai_general_service_end_date",
    "ai_general_time_progress",
    "ai_general_forecast_progress",
    "ai_general_quota_remaining_days",
    "ai_general_actual_remaining_days",
    "aily_special_total_quota",
    "aily_special_time_progress",
    "aily_special_forecast_progress",
    "aily_special_service_start_date",
    "aily_special_service_end_date",
    "account_id",
    "main_tenant",
    "view_source",
    "data_source",
    "scrape_batch",
    "scrape_time",
    "synced_at",
    "raw",
)

MERGE_STRATEGIES = ("last", "sum", "max")


class Reject(dict):
    """Marker type for a rejected record (serialized straight to JSON)."""


def _now() -> datetime:
    return datetime.now(UTC)


def _source(rec: dict) -> dict:
    fields = rec.get("fields")
    return fields if isinstance(fields, dict) else rec


def _lookup(src: dict, lowered: dict, key: str):
    if key in src:
        return src[key]
    return lowered.get(key.lower())


def _get_field(rec: dict, keys: tuple[str, ...], field_map: dict[str, str] | None) -> object:
    src = _source(rec)
    lowered = {k.lower(): v for k, v in src.items() if isinstance(k, str)}
    if field_map:
        for db_key in keys:
            mapped = field_map.get(db_key)
            if mapped is not None:
                value = _lookup(src, lowered, mapped)
                if value is not None:
                    return value
    for key in keys:
        value = _lookup(src, lowered, key)
        if value is not None:
            return value
    return None


def _to_non_neg_int(value: object) -> tuple[int, bool]:
    if value is None or value == "":
        return 0, False
    try:
        number = float(value) if not isinstance(value, bool) else float(int(value))
    except (TypeError, ValueError):
        return 0, True
    if number != number or number in (float("inf"), float("-inf")) or number < 0:
        return 0, True
    return int(number), False


def _to_date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and value > 1e12:
        return datetime.fromtimestamp(value / 1000, tz=UTC).date()
    text = str(value).strip()
    if not DATE_RE.match(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _to_timestamp(value: object) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)) and value > 1e12:
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _to_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def clean_quota_record(
    rec: dict, field_map: dict[str, str] | None = None
) -> tuple[dict | None, str | None, list[str]]:
    """Normalize one quota record → (row, reject_reason, fixed_fields)."""
    if not isinstance(rec, dict):
        return None, "record must be an object", []
    record_id = str(rec.get("recordId") or rec.get("record_id") or "").strip()
    if not record_id:
        return None, "empty recordId", []

    customer_name = str(_get_field(rec, CUSTOMER_KEYS, field_map) or "").strip()
    if not customer_name:
        return None, "empty customerName", []

    raw_date = _get_field(rec, DATE_KEYS, field_map)
    record_date = _to_date(raw_date)
    if record_date is None:
        return None, f"invalid recordDate: {raw_date!r}", []

    fixed: list[str] = []
    total, fixed_total = _to_non_neg_int(_get_field(rec, TOTAL_KEYS, field_map))
    if fixed_total:
        fixed.append("total")

    row: dict = {
        "record_id": record_id,
        "customer_name": customer_name,
        "record_date": record_date,
        "total": total,
    }
    src = _source(rec)
    lowered = {k.lower(): v for k, v in src.items() if isinstance(k, str)}
    extra_map = dict(field_map or {})

    for column in CustomerAiQuota.PRODUCT_COLUMNS:
        keys = [column, *PRODUCT_ALIASES.get(column, ())]
        keys.extend(ext for ext, target in extra_map.items() if target == column)
        value = 0
        for key in keys:
            raw = _lookup(src, lowered, key)
            if raw is None:
                continue
            parsed, was_fixed = _to_non_neg_int(raw)
            value += parsed
            if was_fixed:
                fixed.append(column)
        row[column] = value

    for column, keys in META_KEYS.items():
        raw = None
        for key in keys:
            raw = _lookup(src, lowered, key)
            if raw is not None:
                break
        row[column] = _to_timestamp(raw) if column == "scrape_time" else _to_text(raw)

    return row, None, fixed


def _merge_numeric(prev: dict, cur: dict, strategy: str) -> dict:
    merged = dict(prev)
    merged.update(cur)
    for column in NUMERIC_COLUMNS:
        if strategy == "sum":
            merged[column] = (prev.get(column) or 0) + (cur.get(column) or 0)
        elif strategy == "max":
            merged[column] = max(prev.get(column) or 0, cur.get(column) or 0)
    return merged


def dedup_by_record_id(rows: list[dict], strategy: str = "last") -> tuple[list[dict], int]:
    order: list[str] = []
    bucket: dict[str, dict] = {}
    for row in rows:
        key = row["record_id"]
        if key not in bucket:
            order.append(key)
            bucket[key] = row
        elif strategy == "last":
            bucket[key] = row
        else:
            bucket[key] = _merge_numeric(bucket[key], row, strategy)
    return [bucket[k] for k in order], len(rows) - len(order)


def dedup_by_business_key(rows: list[dict], strategy: str = "last") -> tuple[list[dict], int]:
    order: list[tuple[str, date]] = []
    bucket: dict[tuple[str, date], dict] = {}
    for row in rows:
        key = (row["customer_name"], row["record_date"])
        if key not in bucket:
            order.append(key)
            bucket[key] = row
        elif strategy == "last":
            merged = dict(bucket[key])
            merged.update(row)
            merged["record_id"] = bucket[key]["record_id"]
            bucket[key] = merged
        else:
            merged = _merge_numeric(bucket[key], row, strategy)
            merged["record_id"] = bucket[key]["record_id"]
            bucket[key] = merged
    return [bucket[k] for k in order], len(rows) - len(order)


async def _ensure_customers(db: AsyncSession, names: list[str]) -> dict[str, uuid.UUID]:
    """Create missing customers (legacy auto-sync) and return name → id."""
    if not names:
        return {}
    await db.execute(
        pg_insert(Customer)
        .values(
            [
                {"customer_name": name, "view_source": "ingest-autosync"}
                for name in names
            ]
        )
        .on_conflict_do_nothing(index_elements=["customer_name"])
    )
    rows = (
        await db.execute(
            select(Customer.id, Customer.customer_name).where(Customer.customer_name.in_(names))
        )
    ).all()
    return {row.customer_name: row.id for row in rows}


def _upsert_statement(model, conflict_columns: list[str], update_columns: tuple[str, ...]):
    stmt = pg_insert(model)
    return stmt.on_conflict_do_update(
        index_elements=conflict_columns,
        set_={
            getattr(model, column): stmt.excluded[getattr(model, column).name]
            for column in update_columns
        },
    )


async def _write_quota_rows(db: AsyncSession, rows: list[dict]) -> tuple[int, list[dict]]:
    names = sorted({row["customer_name"] for row in rows})
    id_map = await _ensure_customers(db, names)
    await db.commit()

    for row in rows:
        row["customer_id"] = id_map[row["customer_name"]]

    dates = sorted({row["record_date"] for row in rows})
    existing = (
        await db.execute(
            select(
                CustomerAiQuota.customer_id,
                CustomerAiQuota.record_date,
                CustomerAiQuota.record_id,
            ).where(
                CustomerAiQuota.customer_name.in_(names),
                CustomerAiQuota.record_date.in_(dates),
            )
        )
    ).all()
    existing_keys = {(r.customer_id, r.record_date): r.record_id for r in existing}
    existing_ids = {r.record_id for r in existing}

    inserted = 0
    for row in rows:
        business_key = (row["customer_id"], row["record_date"])
        if business_key in existing_keys:
            row["record_id"] = existing_keys[business_key]
        elif row["record_id"] not in existing_ids:
            inserted += 1
        row["synced_at"] = _now()

    rejected: list[dict] = []
    try:
        await db.execute(
            _upsert_statement(CustomerAiQuota, ["record_id"], QUOTA_UPDATE_COLUMNS), rows
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        log.warning("ingest_quota_unique_conflict", rows=len(rows))
        inserted, rejected = await _write_quota_row_by_row(
            db, rows, existing_keys, existing_ids
        )
    return inserted, rejected


async def _write_quota_row_by_row(
    db: AsyncSession,
    rows: list[dict],
    existing_keys: dict[tuple[uuid.UUID, date], str],
    existing_ids: set[str],
) -> tuple[int, list[dict]]:
    inserted = 0
    rejected: list[dict] = []
    for row in rows:
        is_new = (row["customer_id"], row["record_date"]) not in existing_keys and (
            row["record_id"] not in existing_ids
        )
        try:
            async with db.begin_nested():
                await db.execute(
                    _upsert_statement(
                        CustomerAiQuota, ["customer_id", "record_date"], QUOTA_UPDATE_COLUMNS
                    ),
                    [row],
                )
            if is_new:
                inserted += 1
        except IntegrityError:
            try:
                async with db.begin_nested():
                    payload = dict(row)
                    record_id = payload.pop("record_id")
                    await db.execute(
                        update(CustomerAiQuota)
                        .where(CustomerAiQuota.record_id == record_id)
                        .values(**payload)
                    )
            except Exception as exc:  # noqa: BLE001 - keep the batch going
                rejected.append(Reject(recordId=row["record_id"], reason=type(exc).__name__))
    await db.commit()
    return inserted, rejected


async def ingest_quota(db: AsyncSession, payload: dict) -> dict:
    source = str(payload.get("source") or "unknown")
    options = payload.get("options") or {}
    dry_run = bool(options.get("dryRun"))
    skip_invalid = options.get("skipInvalid") is not False
    strategy = options.get("mergeStrategy")
    strategy = strategy if strategy in MERGE_STRATEGIES else "last"
    field_map = payload.get("fieldMap") or None

    records = payload.get("records") or []
    fixed_fields: dict[str, int] = {}
    rejected: list[dict] = []
    cleaned: list[dict] = []

    for rec in records:
        row, reason, fixed = clean_quota_record(rec, field_map)
        if row is None:
            rejected.append(Reject(recordId=str(rec.get("recordId") or ""), reason=reason))
            if not skip_invalid:
                return _quota_response(
                    False, dry_run, source, len(records), 0, rejected, 0, 0, 0, 0, {}
                )
            continue
        cleaned.append(row)
        for name in fixed:
            fixed_fields[name] = fixed_fields.get(name, 0) + 1

    by_id, deduped_in_batch = dedup_by_record_id(cleaned, strategy)
    deduped_rows, business_deduped = dedup_by_business_key(by_id, strategy)

    inserted = updated = 0
    if not dry_run and deduped_rows:
        inserted, extra_rejected = await _write_quota_rows(db, deduped_rows)
        rejected.extend(extra_rejected)
        updated = len(deduped_rows) - inserted - len(extra_rejected)

    log.info(
        "ingest_quota",
        source=source,
        dry_run=dry_run,
        received=len(records),
        valid=len(cleaned),
        rejected=len(rejected),
        deduped_in_batch=deduped_in_batch,
        business_deduped=business_deduped,
        inserted=inserted,
        updated=updated,
    )
    return _quota_response(
        True,
        dry_run,
        source,
        len(records),
        len(cleaned),
        rejected,
        deduped_in_batch,
        business_deduped,
        inserted,
        updated,
        fixed_fields,
    )


def _quota_response(
    ok: bool,
    dry_run: bool,
    source: str,
    received: int,
    valid: int,
    rejected: list[dict],
    deduped_in_batch: int,
    business_deduped: int,
    inserted: int,
    updated: int,
    fixed_fields: dict[str, int],
) -> dict:
    return {
        "ok": ok,
        "dryRun": dry_run,
        "source": source,
        "stats": {
            "received": received,
            "valid": valid,
            "rejected": rejected,
            "dedupedInBatch": deduped_in_batch,
            "businessDeduped": business_deduped,
            "toWrite": valid - deduped_in_batch - business_deduped,
            "inserted": inserted,
            "updated": updated,
            "fixedFields": fixed_fields,
        },
        "syncedAt": _now().isoformat(),
    }


# --- quota summary -------------------------------------------------------

SUMMARY_META_KEYS = {
    "account_id": ("accountId", "account_id"),
    "main_tenant": ("mainTenant", "main_tenant"),
    "view_source": ("viewSource", "view_source"),
    "data_source": ("dataSource", "data_source"),
    "scrape_batch": ("scrapeBatch", "scrape_batch"),
}
SUMMARY_NUMERIC_KEYS = {
    "ai_general_time_progress": ("aiGeneralTimeProgress",),
    "ai_general_forecast_progress": ("aiGeneralForecastProgress",),
    "aily_special_time_progress": ("ailySpecialTimeProgress",),
    "aily_special_forecast_progress": ("ailySpecialForecastProgress",),
}
SUMMARY_DATE_KEYS = {
    "ai_general_service_start_date": ("aiGeneralServiceStartDate",),
    "ai_general_service_end_date": ("aiGeneralServiceEndDate",),
    "aily_special_service_start_date": ("ailySpecialServiceStartDate",),
    "aily_special_service_end_date": ("ailySpecialServiceEndDate",),
}
SUMMARY_INT_KEYS = {
    "ai_general_quota_remaining_days": ("aiGeneralQuotaRemainingDays",),
    "ai_general_actual_remaining_days": ("aiGeneralActualRemainingDays",),
}
SUMMARY_TOTAL_KEYS = {
    "ai_general_total_quota": ("aiGeneralTotalQuota",),
    "aily_special_total_quota": ("ailySpecialTotalQuota",),
}


def _num_or_none(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    text = str(value).strip()
    if not NUMERIC_RE.match(text):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _int_or_none(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return int(number)


def clean_quota_summary_record(rec: dict) -> tuple[dict | None, str | None]:
    record_id = str(rec.get("recordId") or "").strip()
    if not record_id:
        return None, "recordId 必填且为非空字符串"
    customer_name = str(rec.get("customerName") or "").strip()
    if not customer_name:
        return None, "empty customerName"

    row: dict = {
        "record_id": record_id,
        "customer_name": customer_name,
        "scrape_time": _to_timestamp(rec.get("scrapeTime") or rec.get("scrape_time")),
        "raw": rec,
    }
    for column, keys in SUMMARY_META_KEYS.items():
        row[column] = None
        for key in keys:
            row[column] = _to_text(rec.get(key))
            if row[column] is not None:
                break
    for column, keys in SUMMARY_TOTAL_KEYS.items():
        row[column] = _num_or_none(rec.get(keys[0]))
    for column, keys in SUMMARY_NUMERIC_KEYS.items():
        row[column] = _num_or_none(rec.get(keys[0]))
    for column, keys in SUMMARY_DATE_KEYS.items():
        row[column] = _to_date(rec.get(keys[0]))
    for column, keys in SUMMARY_INT_KEYS.items():
        row[column] = _int_or_none(rec.get(keys[0]))
    row["synced_at"] = _now()
    return row, None


async def ingest_quota_summary(db: AsyncSession, payload: dict) -> dict:
    source = str(payload.get("source") or "c360")
    options = payload.get("options") or {}
    dry_run = bool(options.get("dryRun"))
    records = payload.get("records") or []

    rejected: list[dict] = []
    cleaned: list[dict] = []
    for rec in records:
        row, reason = clean_quota_summary_record(rec)
        if row is None:
            rejected.append(Reject(recordId=str(rec.get("recordId") or ""), reason=reason))
        else:
            cleaned.append(row)

    deduped = list({row["record_id"]: row for row in cleaned}.values())
    inserted = updated = 0
    if not dry_run and deduped:
        names = sorted({row["customer_name"] for row in deduped})
        id_map = await _ensure_customers(db, names)
        await db.commit()
        existing_ids = set(
            (
                await db.execute(
                    select(CustomerAiQuotaSummary.record_id).where(
                        CustomerAiQuotaSummary.record_id.in_([r["record_id"] for r in deduped])
                    )
                )
            ).scalars().all()
        )
        for row in deduped:
            row["customer_id"] = id_map[row["customer_name"]]
        inserted = sum(1 for r in deduped if r["record_id"] not in existing_ids)
        updated = len(deduped) - inserted
        await db.execute(
            _upsert_statement(
                CustomerAiQuotaSummary, ["record_id"], SUMMARY_UPDATE_COLUMNS
            ),
            deduped,
        )
        await db.commit()

    log.info(
        "ingest_quota_summary",
        source=source,
        dry_run=dry_run,
        received=len(records),
        valid=len(cleaned),
        rejected=len(rejected),
        inserted=inserted,
        updated=updated,
    )
    return {
        "ok": True,
        "dryRun": dry_run,
        "source": source,
        "stats": {
            "received": len(records),
            "valid": len(cleaned),
            "rejected": rejected,
            "inserted": inserted,
            "updated": updated,
        },
        "syncedAt": _now().isoformat(),
    }


# --- assignments ---------------------------------------------------------

ASSIGNMENT_FIELDS = {
    "fde_open_id": ("fdeOpenId", "fde_open_id"),
    "fde_name": ("fdeName", "fde_name"),
    "fde_b_open_id": ("fdeBOpenId", "fde_b_open_id"),
    "fde_b_name": ("fdeBName", "fde_b_name"),
    "csm_name": ("csmName", "csm_name"),
    "rm_name": ("rmName", "rm_name"),
    "group_name": ("group", "group_name", "groupName"),
}
ASSIGNMENT_UPDATE_COLUMNS = (
    "customer_id",
    "customer_name",
    *ASSIGNMENT_FIELDS,
    "synced_at",
)


def clean_assignment_record(rec: dict) -> tuple[dict | None, str | None]:
    if not isinstance(rec, dict):
        return None, "record must be an object"
    record_id = str(rec.get("recordId") or rec.get("record_id") or "").strip()
    if not record_id:
        return None, "empty recordId"
    customer_name = str(rec.get("customerName") or rec.get("customer_name") or "").strip()
    if not customer_name:
        return None, "empty customerName"

    row: dict = {
        "record_id": record_id,
        "customer_name": customer_name,
        "synced_at": _to_timestamp(rec.get("synced_at") or rec.get("syncedAt")) or _now(),
    }
    for column, keys in ASSIGNMENT_FIELDS.items():
        row[column] = None
        for key in keys:
            value = rec.get(key)
            if value is not None and str(value).strip():
                row[column] = str(value).strip()
                break
    return row, None


async def ingest_assignments(db: AsyncSession, payload: dict) -> dict:
    source = str(payload.get("source") or "c360")
    options = payload.get("options") or {}
    dry_run = bool(options.get("dryRun"))
    records = payload.get("records") or []

    rejected: list[dict] = []
    cleaned: list[dict] = []
    for rec in records:
        row, reason = clean_assignment_record(rec)
        if row is None:
            rejected.append(Reject(recordId=str(rec.get("recordId") or ""), reason=reason))
        else:
            cleaned.append(row)

    deduped = list({row["record_id"]: row for row in cleaned}.values())
    inserted = updated = 0
    if not dry_run and deduped:
        names = sorted({row["customer_name"] for row in deduped})
        id_map = await _ensure_customers(db, names)
        await db.commit()
        existing_ids = set(
            (
                await db.execute(
                    select(CustomerAssignment.record_id).where(
                        CustomerAssignment.record_id.in_([r["record_id"] for r in deduped])
                    )
                )
            ).scalars().all()
        )
        for row in deduped:
            row["customer_id"] = id_map[row["customer_name"]]
        inserted = sum(1 for r in deduped if r["record_id"] not in existing_ids)
        updated = len(deduped) - inserted
        await db.execute(
            _upsert_statement(
                CustomerAssignment, ["record_id"], ASSIGNMENT_UPDATE_COLUMNS
            ),
            deduped,
        )
        await db.commit()

    log.info(
        "ingest_assignments",
        source=source,
        dry_run=dry_run,
        received=len(records),
        valid=len(cleaned),
        rejected=len(rejected),
        inserted=inserted,
        updated=updated,
    )
    return {
        "ok": True,
        "dryRun": dry_run,
        "source": source,
        "stats": {
            "received": len(records),
            "valid": len(cleaned),
            "rejected": rejected,
            "inserted": inserted,
            "updated": updated,
        },
        "syncedAt": _now().isoformat(),
    }
