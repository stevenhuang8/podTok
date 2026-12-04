"""backlog skip status and show rights note

Revision ID: 5a1e7c3d9b20
Revises: 2f922b0ebfa8
Create Date: 2026-12-04 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5a1e7c3d9b20"
down_revision: str | Sequence[str] | None = "2f922b0ebfa8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add transcript_status 'skipped' (back-catalog episodes left out) and shows.rights_note."""
    # ADD VALUE can't be used in the transaction that adds it, so commit it on its own.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE transcript_status ADD VALUE IF NOT EXISTS 'skipped'")
    op.add_column("shows", sa.Column("rights_note", sa.Text(), nullable=True))


def downgrade() -> None:
    """Postgres can't drop an enum value: skipped episodes go back to pending instead."""
    op.drop_column("shows", "rights_note")
    op.execute(
        "UPDATE episodes SET transcript_status = 'pending' WHERE transcript_status = 'skipped'"
    )
