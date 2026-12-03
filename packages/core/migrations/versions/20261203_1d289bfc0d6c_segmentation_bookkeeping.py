"""segmentation bookkeeping

Revision ID: 1d289bfc0d6c
Revises: f49f93f9a066
Create Date: 2026-12-03 12:51:40.405428

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

segmentation_status = postgresql.ENUM(
    "pending", "processing", "done", "failed", name="segmentation_status"
)


# revision identifiers, used by Alembic.
revision: str = "1d289bfc0d6c"
down_revision: str | Sequence[str] | None = "f49f93f9a066"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    segmentation_status.create(op.get_bind(), checkfirst=True)
    op.add_column(
        "episodes",
        sa.Column(
            "segment_status",
            postgresql.ENUM(name="segmentation_status", create_type=False),
            server_default="pending",
            nullable=False,
        ),
    )
    op.add_column(
        "episodes",
        sa.Column("segment_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("episodes", sa.Column("segment_error", sa.Text(), nullable=True))
    op.add_column(
        "episodes", sa.Column("segment_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index("ix_episodes_segment_status", "episodes", ["segment_status"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_episodes_segment_status", table_name="episodes")
    op.drop_column("episodes", "segment_started_at")
    op.drop_column("episodes", "segment_error")
    op.drop_column("episodes", "segment_attempts")
    op.drop_column("episodes", "segment_status")
    segmentation_status.drop(op.get_bind(), checkfirst=True)
