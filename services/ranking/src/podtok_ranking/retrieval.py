"""Nearest-neighbour retrieval over segment embeddings (pgvector HNSW, cosine distance).

The index (`ix_segments_embedding_servable_hnsw`) is partial: it holds only servable
segments, review_status = 'approved' and audio_url IS NOT NULL. Every query here repeats
that predicate exactly, which is what lets Postgres use the index.

Two pgvector settings, scoped to the current transaction with SET LOCAL:

- `hnsw.ef_search`: the size of the candidate list. An HNSW scan returns at most this many
  rows (default 40), so it must be above the LIMIT; we use max(200, 2k). 200 vs 100 costs
  ~1 ms and buys 1-2 points of recall (see NOTES/task-10).
- `hnsw.iterative_scan = relaxed_order` (pgvector 0.8+): if per-listener filters (family
  mode, needs-visuals, already heard) remove candidates, the scan keeps going instead of
  returning fewer than k rows. Relaxed order can return rows slightly out of order, so the
  scan runs in a MATERIALIZED CTE and the outer query sorts by distance.
"""

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from podtok_core.db import SegmentPool

# Must match the index predicate in the model / migration, character for character in
# meaning (Postgres proves the query predicate implies the index predicate).
SERVABLE_SQL = "s.review_status = 'approved' AND s.audio_url IS NOT NULL"
MIN_EF_SEARCH = 200
MAX_EF_SEARCH = 1_000


@dataclass(frozen=True)
class Neighbor:
    segment_id: uuid.UUID
    distance: float  # cosine distance, 0 (same direction) to 2 (opposite)

    @property
    def similarity(self) -> float:
        return 1.0 - self.distance


def configure_ann(session: Session, k: int) -> None:
    """Session settings for one ANN query (last until the transaction ends)."""
    ef = min(MAX_EF_SEARCH, max(MIN_EF_SEARCH, 2 * k))
    session.execute(text(f"SET LOCAL hnsw.ef_search = {ef}"))
    session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))


def _vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(x):.7g}" for x in vector) + "]"


def nearest_segments(
    session: Session,
    vector: Sequence[float],
    k: int = 50,
    *,
    family_mode: bool = False,
    exclude_ids: Collection[uuid.UUID] = (),
    pools: Collection[SegmentPool] = (SegmentPool.TEST, SegmentPool.MAIN),
    require_intro: bool = False,
) -> list[Neighbor]:
    """The k servable segments closest to `vector`, nearest first.

    Always excludes segments that need visuals; with `family_mode`, explicit ones too; with
    `require_intro`, ones without a spoken intro yet (the feed needs one).
    """
    if k <= 0:
        return []
    configure_ann(session, k)
    filters = [
        SERVABLE_SQL,
        # The index holds no NULL embeddings, but a plan without the index would rank them.
        "s.embedding IS NOT NULL",
        "NOT s.needs_visuals",
        "s.pool = ANY(CAST(:pools AS segment_pool[]))",
    ]
    params: dict = {
        "q": _vector_literal(vector),
        "k": k,
        "pools": [p.value for p in pools],
    }
    if family_mode:
        filters.append("NOT s.explicit")
    if require_intro:
        filters.append("s.intro_audio_url IS NOT NULL")
    if exclude_ids:
        filters.append("s.id <> ALL(:exclude)")
        params["exclude"] = list(exclude_ids)
    sql = f"""
        WITH nearest AS MATERIALIZED (
            SELECT s.id, s.embedding <=> CAST(:q AS vector) AS distance
            FROM segments s
            WHERE {" AND ".join(filters)}
            ORDER BY s.embedding <=> CAST(:q AS vector)
            LIMIT :k
        )
        SELECT id, distance FROM nearest ORDER BY distance, id
    """
    rows = session.execute(text(sql), params).all()
    return [Neighbor(row.id, float(row.distance)) for row in rows]


def explain_nearest(session: Session, vector: Sequence[float], k: int = 50) -> str:
    """The query plan of a plain nearest_segments query (for checks and debugging)."""
    configure_ann(session, k)
    rows = session.execute(
        text(
            f"""EXPLAIN SELECT s.id FROM segments s WHERE {SERVABLE_SQL}
            AND s.embedding IS NOT NULL AND NOT s.needs_visuals
            ORDER BY s.embedding <=> CAST(:q AS vector) LIMIT :k"""
        ),
        {"q": _vector_literal(vector), "k": k},
    ).all()
    return "\n".join(r[0] for r in rows)


def reindex(engine: Engine) -> None:
    """Rebuild the ANN index without blocking reads or writes.

    Inserting rows one by one into a live HNSW index gives a lower-quality graph than
    building it over all the rows at once (recall 0.89 vs 0.97 on the same 10k vectors).
    Run this after bulk loads such as the seed backfill. Needs autocommit (REINDEX
    CONCURRENTLY can't run in a transaction).
    """
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("REINDEX INDEX CONCURRENTLY ix_segments_embedding_servable_hnsw"))
