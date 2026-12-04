"""enrichment bookkeeping and llm cache

Revision ID: acc8baed452a
Revises: 1d289bfc0d6c
Create Date: 2026-12-03 13:01:12.707284

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

enrichment_status = postgresql.ENUM(
    "pending", "processing", "done", "failed", name="enrichment_status"
)

# revision identifiers, used by Alembic.
revision: str = "acc8baed452a"
down_revision: str | Sequence[str] | None = "1d289bfc0d6c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "llm_cache",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("response", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_llm_cache")),
    )
    enrichment_status.create(op.get_bind(), checkfirst=True)
    op.add_column(
        "segments",
        sa.Column(
            "enrich_status",
            postgresql.ENUM(name="enrichment_status", create_type=False),
            server_default="pending",
            nullable=False,
        ),
    )
    op.add_column(
        "segments",
        sa.Column("enrich_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("segments", sa.Column("enrich_error", sa.Text(), nullable=True))
    op.add_column(
        "segments", sa.Column("enrich_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index("ix_segments_enrich_status", "segments", ["enrich_status"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_segments_enrich_status", table_name="segments")
    op.drop_column("segments", "enrich_started_at")
    op.drop_column("segments", "enrich_error")
    op.drop_column("segments", "enrich_attempts")
    op.drop_column("segments", "enrich_status")
    enrichment_status.drop(op.get_bind(), checkfirst=True)
    op.drop_table("llm_cache")
