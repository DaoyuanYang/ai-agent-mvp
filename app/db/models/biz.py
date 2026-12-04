"""SQLAlchemy models for the `biz` schema (dashboard business data).

Source of truth: the 2026-07-17 production snapshot export
(`xinqidian/03_topics/customer-ai-quota/snapshots/...`). Column semantics
mirror the legacy Miaoda dashboard so aggregate numbers stay comparable.
Each table keeps a `raw` JSONB copy of the source row for columns that are
not promoted to first-class fields.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

SCHEMA = "biz"

_TS = DateTime(timezone=True)


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        Index("ix_customers_aliases_gin", "aliases", postgresql_using="gin"),
        Index(
            "ix_customers_name_trgm",
            "customer_name",
            postgresql_using="gin",
            postgresql_ops={"customer_name": "gin_trgm_ops"},
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    record_id: Mapped[str | None] = mapped_column(String(128))
    customer_name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    account_id: Mapped[str | None] = mapped_column(Text)
    main_tenant: Mapped[str | None] = mapped_column(Text)
    view_source: Mapped[str | None] = mapped_column(Text)
    last_30d_consumption: Mapped[int | None] = mapped_column(Integer)
    detail_accessible: Mapped[bool | None] = mapped_column(Boolean)
    ai_usage_link: Mapped[dict | None] = mapped_column(JSONB)
    extra: Mapped[dict | None] = mapped_column(JSONB)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default="{}")
    raw: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(_TS, server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(_TS, server_default=text("now()"))


class CustomerAiQuota(Base):
    """Daily AI usage per customer, wide format (13 product columns)."""

    __tablename__ = "customer_ai_quota"
    __table_args__ = (
        UniqueConstraint("customer_id", "record_date", name="uq_quota_customer_date"),
        Index("ix_quota_customer_date", "customer_id", "record_date"),
        Index("ix_quota_date", "record_date"),
        {"schema": SCHEMA},
    )

    record_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{SCHEMA}.customers.id")
    )
    customer_name: Mapped[str] = mapped_column(Text, nullable=False)
    record_date: Mapped[date] = mapped_column(Date, nullable=False)
    total: Mapped[int | None] = mapped_column(Integer)

    bitable_ai: Mapped[int | None] = mapped_column("bitable_ai", Integer)  # 多维表格 AI
    miaoda: Mapped[int | None] = mapped_column(Integer)  # 妙搭
    doc_ai_summary: Mapped[int | None] = mapped_column(Integer)  # 文档 AI 速览
    smart_minutes: Mapped[int | None] = mapped_column(Integer)  # 智能纪要
    knowledge_qa: Mapped[int | None] = mapped_column(Integer)  # 知识问答
    feishu_openclaw: Mapped[int | None] = mapped_column(Integer)  # 飞书 OpenClaw
    feishu_apaas: Mapped[int | None] = mapped_column(Integer)  # 飞书 aPaaS
    aily_pro: Mapped[int | None] = mapped_column(Integer)  # 飞书 aily 专业版
    aily_dedicated: Mapped[int | None] = mapped_column(Integer)  # 飞书 aily 专用额度
    aily_app: Mapped[int | None] = mapped_column(Integer)  # 飞书 aily 应用
    aily_companion: Mapped[int | None] = mapped_column(Integer)  # 飞书 aily 智能伙伴
    aily_agent: Mapped[int | None] = mapped_column(Integer)  # 飞书 aily 智能体
    feishu_project_ai: Mapped[int | None] = mapped_column(Integer)  # 飞书项目 AI

    account_id: Mapped[str | None] = mapped_column(Text)
    main_tenant: Mapped[str | None] = mapped_column(Text)
    view_source: Mapped[str | None] = mapped_column(Text)
    data_source: Mapped[str | None] = mapped_column(Text)
    data_incomplete: Mapped[bool | None] = mapped_column(Boolean)
    scrape_batch: Mapped[str | None] = mapped_column(Text)
    scrape_time: Mapped[datetime | None] = mapped_column(_TS)
    synced_at: Mapped[datetime | None] = mapped_column(_TS)

    PRODUCT_COLUMNS = (
        "bitable_ai",
        "miaoda",
        "doc_ai_summary",
        "smart_minutes",
        "knowledge_qa",
        "feishu_openclaw",
        "feishu_apaas",
        "aily_pro",
        "aily_dedicated",
        "aily_app",
        "aily_companion",
        "aily_agent",
        "feishu_project_ai",
    )


class CustomerAiQuotaSummary(Base):
    __tablename__ = "customer_ai_quota_summary"
    __table_args__ = (
        Index("ix_quota_summary_customer", "customer_id"),
        {"schema": SCHEMA},
    )

    record_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{SCHEMA}.customers.id")
    )
    customer_name: Mapped[str] = mapped_column(Text, nullable=False)

    ai_general_total_quota: Mapped[float | None] = mapped_column(Numeric(18, 2))
    ai_general_service_start_date: Mapped[date | None] = mapped_column(Date)
    ai_general_service_end_date: Mapped[date | None] = mapped_column(Date)
    ai_general_time_progress: Mapped[float | None] = mapped_column(Numeric(10, 4))
    ai_general_forecast_progress: Mapped[float | None] = mapped_column(Numeric(10, 4))
    ai_general_quota_remaining_days: Mapped[int | None] = mapped_column(Integer)
    ai_general_actual_remaining_days: Mapped[int | None] = mapped_column(Integer)

    aily_special_total_quota: Mapped[float | None] = mapped_column(Numeric(18, 2))
    aily_special_time_progress: Mapped[float | None] = mapped_column(Numeric(10, 4))
    aily_special_forecast_progress: Mapped[float | None] = mapped_column(Numeric(10, 4))
    aily_special_service_start_date: Mapped[date | None] = mapped_column(Date)
    aily_special_service_end_date: Mapped[date | None] = mapped_column(Date)

    account_id: Mapped[str | None] = mapped_column(Text)
    main_tenant: Mapped[str | None] = mapped_column(Text)
    view_source: Mapped[str | None] = mapped_column(Text)
    data_source: Mapped[str | None] = mapped_column(Text)
    scrape_batch: Mapped[str | None] = mapped_column(Text)
    scrape_time: Mapped[datetime | None] = mapped_column(_TS)
    synced_at: Mapped[datetime | None] = mapped_column(_TS)
    raw: Mapped[dict | None] = mapped_column(JSONB)


class CustomerQuotaEntitlement(Base):
    __tablename__ = "customer_quota_entitlement"
    __table_args__ = (
        Index("ix_entitlement_customer", "customer_id"),
        {"schema": SCHEMA},
    )

    record_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{SCHEMA}.customers.id")
    )
    customer_name: Mapped[str] = mapped_column(Text, nullable=False)

    total_storage_limit_gb: Mapped[float | None] = mapped_column(Numeric(18, 2))
    total_storage_used_gb: Mapped[float | None] = mapped_column(Numeric(18, 2))
    vc_meeting_limit_min: Mapped[float | None] = mapped_column(Numeric(18, 2))
    vc_meeting_used_min: Mapped[float | None] = mapped_column(Numeric(18, 2))
    bitable_automation_limit: Mapped[float | None] = mapped_column(Numeric(18, 2))
    bitable_automation_used: Mapped[float | None] = mapped_column(Numeric(18, 2))
    doc_parse_limit_per_month: Mapped[float | None] = mapped_column(Numeric(18, 2))
    doc_parse_used: Mapped[float | None] = mapped_column(Numeric(18, 2))
    pstn_limit_min: Mapped[float | None] = mapped_column(Numeric(18, 2))
    pstn_used_min: Mapped[float | None] = mapped_column(Numeric(18, 2))
    buzz_limit: Mapped[float | None] = mapped_column(Numeric(18, 2))
    buzz_used: Mapped[float | None] = mapped_column(Numeric(18, 2))
    max_meeting_duration_limit_min: Mapped[float | None] = mapped_column(Numeric(18, 2))
    max_meeting_duration_used_min: Mapped[float | None] = mapped_column(Numeric(18, 2))
    max_meeting_participants_limit: Mapped[float | None] = mapped_column(Numeric(18, 2))
    max_meeting_participants_used: Mapped[float | None] = mapped_column(Numeric(18, 2))
    helpdesk_limit: Mapped[float | None] = mapped_column(Numeric(18, 2))
    helpdesk_used: Mapped[float | None] = mapped_column(Numeric(18, 2))
    group_member_limit: Mapped[float | None] = mapped_column(Numeric(18, 2))
    group_member_used: Mapped[float | None] = mapped_column(Numeric(18, 2))
    openapi_call_limit: Mapped[float | None] = mapped_column(Numeric(18, 2))
    openapi_call_used: Mapped[float | None] = mapped_column(Numeric(18, 2))
    anycross_limit: Mapped[float | None] = mapped_column(Numeric(18, 2))
    anycross_used: Mapped[float | None] = mapped_column(Numeric(18, 2))

    account_id: Mapped[str | None] = mapped_column(Text)
    main_tenant: Mapped[str | None] = mapped_column(Text)
    view_source: Mapped[str | None] = mapped_column(Text)
    data_source: Mapped[str | None] = mapped_column(Text)
    scrape_batch: Mapped[str | None] = mapped_column(Text)
    scrape_time: Mapped[datetime | None] = mapped_column(_TS)
    synced_at: Mapped[datetime | None] = mapped_column(_TS)
    raw: Mapped[dict | None] = mapped_column(JSONB)


class CustomerProfile(Base):
    """97-column customer profile: hot columns promoted, full row in `raw`."""

    __tablename__ = "customer_profile"
    __table_args__ = (
        Index("ix_profile_customer_name", "customer_name"),
        Index("ix_profile_industry", "industry_l1", "industry_l2"),
        {"schema": SCHEMA},
    )

    record_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{SCHEMA}.customers.id")
    )
    customer_name: Mapped[str] = mapped_column(Text, nullable=False)

    customer_nick_name: Mapped[str | None] = mapped_column(Text)
    customer_status: Mapped[str | None] = mapped_column(Text)
    customer_level: Mapped[str | None] = mapped_column(Text)
    target_customer_type: Mapped[str | None] = mapped_column(Text)
    customer_archive: Mapped[str | None] = mapped_column(Text)
    employee_range: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str | None] = mapped_column(Text)
    province: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    industry_l1: Mapped[str | None] = mapped_column(Text)
    industry_l2: Mapped[str | None] = mapped_column(Text)
    industry_l3: Mapped[str | None] = mapped_column(Text)
    industry_l4: Mapped[str | None] = mapped_column(Text)

    effective_arr_cny: Mapped[float | None] = mapped_column(Numeric(18, 2))
    csm_owner: Mapped[str | None] = mapped_column(Text)
    csm_level: Mapped[str | None] = mapped_column(Text)
    usage_depth: Mapped[str | None] = mapped_column(Text)
    risk_type: Mapped[str | None] = mapped_column(Text)
    risk_event: Mapped[str | None] = mapped_column(Text)
    exec_connection: Mapped[str | None] = mapped_column(Text)
    cto_connection: Mapped[str | None] = mapped_column(Text)
    exec_awareness: Mapped[str | None] = mapped_column(Text)

    opportunity_count: Mapped[int | None] = mapped_column(Integer)
    opportunity_new_count: Mapped[int | None] = mapped_column(Integer)
    opportunity_renewal_count: Mapped[int | None] = mapped_column(Integer)
    opportunity_expansion_count: Mapped[int | None] = mapped_column(Integer)
    opportunity_lost_count: Mapped[int | None] = mapped_column(Integer)
    opportunity_won_arr_total: Mapped[float | None] = mapped_column(Numeric(18, 2))
    opportunity_total_sales_cny: Mapped[float | None] = mapped_column(Numeric(18, 2))
    latest_opp_close_date: Mapped[date | None] = mapped_column(Date)

    master_agreement_no: Mapped[str | None] = mapped_column(Text)
    master_agreement_type: Mapped[str | None] = mapped_column(Text)
    master_agreement_status: Mapped[str | None] = mapped_column(Text)
    master_agreement_effective_date: Mapped[date | None] = mapped_column(Date)
    master_agreement_expiry_date: Mapped[date | None] = mapped_column(Date)

    contact_count: Mapped[int | None] = mapped_column(Integer)
    kdm_count: Mapped[int | None] = mapped_column(Integer)
    cycle_ai_consume_amount_cny: Mapped[float | None] = mapped_column(Numeric(18, 2))
    cycle_daily_ai_arpu: Mapped[float | None] = mapped_column(Numeric(18, 4))
    cycle_daily_active_users: Mapped[int | None] = mapped_column(Integer)

    view_source: Mapped[str | None] = mapped_column(Text)
    scrape_batch: Mapped[str | None] = mapped_column(Text)
    scrape_time: Mapped[datetime | None] = mapped_column(_TS)
    synced_at: Mapped[datetime | None] = mapped_column(_TS)
    raw: Mapped[dict | None] = mapped_column(JSONB)


class CustomerContact(Base):
    __tablename__ = "customer_contact"
    __table_args__ = (
        Index("ix_contact_customer", "customer_id"),
        {"schema": SCHEMA},
    )

    record_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{SCHEMA}.customers.id")
    )
    customer_name: Mapped[str] = mapped_column(Text, nullable=False)
    contact_name: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    kdm: Mapped[bool | None] = mapped_column(Boolean)
    role_label: Mapped[str | None] = mapped_column(Text)
    position: Mapped[str | None] = mapped_column(Text)
    department: Mapped[str | None] = mapped_column(Text)
    account_id: Mapped[str | None] = mapped_column(Text)
    scrape_batch: Mapped[str | None] = mapped_column(Text)
    scrape_time: Mapped[datetime | None] = mapped_column(_TS)
    synced_at: Mapped[datetime | None] = mapped_column(_TS)
    raw: Mapped[dict | None] = mapped_column(JSONB)


class CustomerServiceTicket(Base):
    __tablename__ = "customer_service_ticket"
    __table_args__ = (
        Index("ix_ticket_customer", "customer_id"),
        Index("ix_ticket_status", "service_status"),
        {"schema": SCHEMA},
    )

    record_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{SCHEMA}.customers.id")
    )
    customer_name: Mapped[str] = mapped_column(Text, nullable=False)
    service_ticket_no: Mapped[str | None] = mapped_column(Text)
    service_tenant: Mapped[str | None] = mapped_column(Text)
    service_product_line: Mapped[str | None] = mapped_column(Text)
    service_status: Mapped[str | None] = mapped_column(Text)
    csm_owner: Mapped[str | None] = mapped_column(Text)
    service_product_arr_cny: Mapped[float | None] = mapped_column(Numeric(18, 2))
    service_risk: Mapped[str | None] = mapped_column(Text)
    business_risk: Mapped[str | None] = mapped_column(Text)
    account_id: Mapped[str | None] = mapped_column(Text)
    scrape_batch: Mapped[str | None] = mapped_column(Text)
    scrape_time: Mapped[datetime | None] = mapped_column(_TS)
    synced_at: Mapped[datetime | None] = mapped_column(_TS)
    raw: Mapped[dict | None] = mapped_column(JSONB)


class CustomerAssignment(Base):
    __tablename__ = "customer_assignments"
    __table_args__ = (
        Index("ix_assignments_customer", "customer_id"),
        Index("ix_assignments_fde", "fde_open_id"),
        {"schema": SCHEMA},
    )

    record_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{SCHEMA}.customers.id")
    )
    customer_name: Mapped[str] = mapped_column(Text, nullable=False)
    fde_open_id: Mapped[str | None] = mapped_column(Text)
    fde_name: Mapped[str | None] = mapped_column(Text)
    fde_b_open_id: Mapped[str | None] = mapped_column(Text)
    fde_b_name: Mapped[str | None] = mapped_column(Text)
    csm_name: Mapped[str | None] = mapped_column(Text)
    rm_name: Mapped[str | None] = mapped_column(Text)
    group_name: Mapped[str | None] = mapped_column("group", Text)
    synced_at: Mapped[datetime | None] = mapped_column(_TS)
    raw: Mapped[dict | None] = mapped_column(JSONB)


class ImportRun(Base):
    __tablename__ = "import_runs"

    __table_args__ = ({"schema": SCHEMA},)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    started_at: Mapped[datetime] = mapped_column(_TS, server_default=text("now()"))
    finished_at: Mapped[datetime | None] = mapped_column(_TS)
    counts: Mapped[dict | None] = mapped_column(JSONB)
    checks: Mapped[dict | None] = mapped_column(JSONB)
