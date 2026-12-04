"""safety checks and review

Revision ID: 0d6704ca84ed
Revises: acc8baed452a
Create Date: 2026-12-03 19:12:46.132936

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

moderation_status = postgresql.ENUM(
    "pending", "processing", "done", "failed", name="moderation_status"
)

# revision identifiers, used by Alembic.
revision: str = "0d6704ca84ed"
down_revision: str | Sequence[str] | None = "acc8baed452a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    moderation_status.create(op.get_bind(), checkfirst=True)
    op.add_column(
        "segments",
        sa.Column(
            "moderation_status",
            postgresql.ENUM(name="moderation_status", create_type=False),
            server_default="pending",
            nullable=False,
        ),
    )
    op.add_column(
        "segments",
        sa.Column("moderation_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("segments", sa.Column("moderation_error", sa.Text(), nullable=True))
    op.add_column(
        "segments", sa.Column("moderation_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "segments",
        sa.Column("moderation", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "segments",
        sa.Column(
            "review_flags",
            sa.ARRAY(sa.String(length=64)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.add_column("segments", sa.Column("reviewed_by", sa.UUID(), nullable=True))
    op.add_column("segments", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("segments", sa.Column("review_notes", sa.Text(), nullable=True))
    op.create_index(
        "ix_segments_moderation_status", "segments", ["moderation_status"], unique=False
    )
    op.create_foreign_key(
        op.f("fk_segments_reviewed_by_users"),
        "segments",
        "users",
        ["reviewed_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column(
        "users",
        sa.Column("is_admin", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("users", "is_admin")
    op.drop_constraint(op.f("fk_segments_reviewed_by_users"), "segments", type_="foreignkey")
    op.drop_index("ix_segments_moderation_status", table_name="segments")
    op.drop_column("segments", "review_notes")
    op.drop_column("segments", "reviewed_at")
    op.drop_column("segments", "reviewed_by")
    op.drop_column("segments", "review_flags")
    op.drop_column("segments", "moderation")
    op.drop_column("segments", "moderation_started_at")
    op.drop_column("segments", "moderation_error")
    op.drop_column("segments", "moderation_attempts")
    op.drop_column("segments", "moderation_status")
    moderation_status.drop(op.get_bind(), checkfirst=True)
