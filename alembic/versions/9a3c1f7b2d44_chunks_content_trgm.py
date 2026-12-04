"""chunks content trigram index for hybrid retrieval

Revision ID: 9a3c1f7b2d44
Revises: 7d1f2a9c4b10
Create Date: 2026-12-04 14:05:00

"""
from collections.abc import Sequence

from alembic import op

revision: str = "9a3c1f7b2d44"
down_revision: str | None = "7d1f2a9c4b10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_index(
        "ix_chunks_content_trgm",
        "chunks",
        ["content"],
        schema="agent",
        postgresql_using="gin",
        postgresql_ops={"content": "gin_trgm_ops"},
    )


def downgrade() -> None:
    op.drop_index(
        "ix_chunks_content_trgm",
        table_name="chunks",
        schema="agent",
        postgresql_using="gin",
        postgresql_ops={"content": "gin_trgm_ops"},
    )
