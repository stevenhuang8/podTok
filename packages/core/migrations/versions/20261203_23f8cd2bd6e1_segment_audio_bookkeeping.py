"""segment audio bookkeeping

Revision ID: 23f8cd2bd6e1
Revises: 1eaa029e286e
Create Date: 2026-12-03 19:44:55.887730

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

audio_status = postgresql.ENUM("pending", "processing", "done", "failed", name="audio_status")


# revision identifiers, used by Alembic.
revision: str = "23f8cd2bd6e1"
down_revision: str | Sequence[str] | None = "1eaa029e286e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    audio_status.create(op.get_bind(), checkfirst=True)
    op.add_column("segments", sa.Column("audio_loudness_lufs", sa.Float(), nullable=True))
    op.add_column(
        "segments",
        sa.Column(
            "audio_status",
            postgresql.ENUM(name="audio_status", create_type=False),
            server_default="pending",
            nullable=False,
        ),
    )
    op.add_column(
        "segments",
        sa.Column("audio_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("segments", sa.Column("audio_error", sa.Text(), nullable=True))
    op.add_column(
        "segments", sa.Column("audio_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index("ix_segments_audio_status", "segments", ["audio_status"], unique=False)
    # Segments that already have audio don't need it again.
    op.execute("UPDATE segments SET audio_status = 'done' WHERE audio_url IS NOT NULL")


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_segments_audio_status", table_name="segments")
    op.drop_column("segments", "audio_started_at")
    op.drop_column("segments", "audio_error")
    op.drop_column("segments", "audio_attempts")
    op.drop_column("segments", "audio_status")
    op.drop_column("segments", "audio_loudness_lufs")
    audio_status.drop(op.get_bind(), checkfirst=True)
