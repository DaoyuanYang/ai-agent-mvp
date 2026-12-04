"""users.role default member

Revision ID: 7d1f2a9c4b10
Revises: 86008ab71c50
Create Date: 2026-12-04 13:25:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7d1f2a9c4b10"
down_revision: str | None = "86008ab71c50"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "users", "role", server_default="member", existing_type=sa.Text(), schema="agent"
    )


def downgrade() -> None:
    op.alter_column(
        "users", "role", server_default="viewer", existing_type=sa.Text(), schema="agent"
    )
