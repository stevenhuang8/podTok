"""servable segments ann index

Revision ID: 2f922b0ebfa8
Revises: 23f8cd2bd6e1
Create Date: 2026-12-03 20:30:48.553435

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2f922b0ebfa8"
down_revision: str | Sequence[str] | None = "23f8cd2bd6e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


HNSW = {
    "postgresql_using": "hnsw",
    "postgresql_with": {"m": 16, "ef_construction": 128},
    "postgresql_ops": {"embedding": "vector_cosine_ops"},
}
SERVABLE = "review_status = 'approved' AND audio_url IS NOT NULL"


def upgrade() -> None:
    """Replace the all-segments HNSW index with one over servable segments only."""
    op.drop_index("ix_segments_embedding_hnsw", table_name="segments")
    op.create_index(
        "ix_segments_embedding_servable_hnsw",
        "segments",
        ["embedding"],
        postgresql_where=sa.text(SERVABLE),
        **HNSW,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_segments_embedding_servable_hnsw", table_name="segments")
    op.create_index(
        "ix_segments_embedding_hnsw",
        "segments",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
