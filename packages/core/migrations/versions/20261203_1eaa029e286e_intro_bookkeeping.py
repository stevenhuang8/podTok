"""intro bookkeeping

Revision ID: 1eaa029e286e
Revises: 0d6704ca84ed
Create Date: 2026-12-03 19:29:42.546023

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

intro_status = postgresql.ENUM("pending", "processing", "done", "failed", name="intro_status")


# revision identifiers, used by Alembic.
revision: str = "1eaa029e286e"
down_revision: str | Sequence[str] | None = "0d6704ca84ed"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    intro_status.create(op.get_bind(), checkfirst=True)
    op.add_column("segments", sa.Column("intro_duration_ms", sa.Integer(), nullable=True))
    op.add_column(
        "segments",
        sa.Column(
            "intro_status",
            postgresql.ENUM(name="intro_status", create_type=False),
            server_default="pending",
            nullable=False,
        ),
    )
    op.add_column(
        "segments",
        sa.Column("intro_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("segments", sa.Column("intro_error", sa.Text(), nullable=True))
    op.add_column(
        "segments", sa.Column("intro_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index("ix_segments_intro_status", "segments", ["intro_status"], unique=False)
    # Segments that already have intro audio don't need another.
    op.execute("UPDATE segments SET intro_status = 'done' WHERE intro_audio_url IS NOT NULL")


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_segments_intro_status", table_name="segments")
    op.drop_column("segments", "intro_started_at")
    op.drop_column("segments", "intro_error")
    op.drop_column("segments", "intro_attempts")
    op.drop_column("segments", "intro_status")
    op.drop_column("segments", "intro_duration_ms")
    intro_status.drop(op.get_bind(), checkfirst=True)
