"""Free-SQL guard: read-only, whitelisted, bounded.

The agent's curated tools cover the golden questions; this is the escape
hatch for managers/admins only. Four layers:

1. statement shape: exactly one SELECT/WITH statement, no semicolons;
2. keyword denylist (DDL/DML/volatile functions);
3. table whitelist (biz staging tables only — never `agent` or catalogs);
4. runtime bounds: READ ONLY transaction, statement_timeout, row limit.
"""

from __future__ import annotations

import re

MAX_ROWS = 200
TIMEOUT_MS = 5000

ALLOWED_TABLES = {
    "biz.customers",
    "biz.customer_ai_quota",
    "biz.customer_ai_quota_summary",
    "biz.customer_profile",
    "biz.customer_assignments",
    "biz.customer_quota_entitlement",
    "biz.customer_contact",
    "biz.customer_service_ticket",
}

FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|call|do|"
    r"vacuum|analyze|refresh|reindex|listen|notify|set|reset|prepare|execute|"
    r"pg_sleep|pg_read_file|pg_ls_dir|lo_import|dblink|current_setting)\b",
    re.IGNORECASE,
)
TABLE_REF = re.compile(r"\b(?:from|join)\s+([a-zA-Z_][\w.]*)", re.IGNORECASE)


class SQLGuardError(ValueError):
    pass


def _strip_literals(sql: str) -> str:
    """Remove quoted strings so keyword checks don't trip on data literals."""
    return re.sub(r"'([^']|'')*'", "''", sql)


def validate(sql: str) -> str:
    text = sql.strip()
    if not text:
        raise SQLGuardError("SQL 为空")
    if text.endswith(";"):
        text = text[:-1].rstrip()
    if ";" in text:
        raise SQLGuardError("只允许单条语句")
    stripped = _strip_literals(text)
    if not re.match(r"^\s*(select|with)\b", stripped, re.IGNORECASE):
        raise SQLGuardError("只允许 SELECT / WITH 查询")
    if FORBIDDEN.search(stripped):
        raise SQLGuardError("查询包含禁止的关键字或函数")
    if "information_schema" in stripped.lower() or "pg_catalog" in stripped.lower():
        raise SQLGuardError("不允许访问系统目录")
    # Quoted identifiers would bypass the unquoted table whitelist below.
    if '"' in stripped:
        raise SQLGuardError("不支持双引号标识符")

    tables = {match.group(1).lower() for match in TABLE_REF.finditer(stripped)}
    tables = {table.rstrip(")") for table in tables}
    cte_names = {
        match.group(1).lower()
        for match in re.finditer(r"(?:with|,)\s+([a-z_]\w*)\s+as\s*\(", stripped, re.IGNORECASE)
    }
    bad = {
        table
        for table in tables
        if "." in table and table not in ALLOWED_TABLES
    }
    if bad:
        raise SQLGuardError(f"表不在白名单：{', '.join(sorted(bad))}")
    unknown_unqualified = {table for table in tables if "." not in table and table not in cte_names}
    if unknown_unqualified:
        raise SQLGuardError(f"表必须使用 biz schema 全名：{', '.join(sorted(unknown_unqualified))}")
    if not tables - cte_names:
        raise SQLGuardError("必须查询 biz 白名单表")

    if re.search(r"\blimit\b", stripped, re.IGNORECASE) is None:
        text = f"{text}\nLIMIT {MAX_ROWS}"
    return text
