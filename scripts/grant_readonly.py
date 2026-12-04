"""Grant the read-only role SELECT on the biz schema (idempotent).

Runs from the API entrypoint after migrations. Local setups without a
read-only role skip silently.
"""

import asyncio
import os
import re

from sqlalchemy import text

from app.db.session import dispose_engine, get_engine

ROLE = os.environ.get("READONLY_DB_ROLE", "agent_readonly")


async def main() -> int:
    # Identifiers cannot be bound as parameters; validate strictly.
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", ROLE):
        print(f"invalid READONLY_DB_ROLE: {ROLE}")
        return 1

    statements = [
        f"GRANT USAGE ON SCHEMA biz TO {ROLE}",
        f"GRANT SELECT ON ALL TABLES IN SCHEMA biz TO {ROLE}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA biz GRANT SELECT ON TABLES TO {ROLE}",
    ]
    engine = get_engine()
    try:
        async with engine.begin() as conn:
            role_exists = (
                await conn.execute(
                    text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": ROLE}
                )
            ).scalar_one_or_none()
            if not role_exists:
                print(f"role {ROLE} does not exist; skipping grants")
                return 0
            for statement in statements:
                await conn.execute(text(statement))
        print(f"granted SELECT on biz to {ROLE}")
    finally:
        await dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
