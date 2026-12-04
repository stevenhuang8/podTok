"""ANN benchmark: latency, recall against exact search, and index build time.

Runs inside one transaction that is always rolled back, so it can point at any database
(the dev database by default) without leaving anything behind. It inserts N synthetic
servable segments, then:

- latency: Q nearest_segments() calls, timed end to end from Python (p50/p95/max);
- recall@k: each ANN result against the exact top k from a sequential scan (index off);
- build: CREATE INDEX (HNSW, m=16, ef_construction=128, as the real index) over the N
  vectors in a temp table, and the time the inserts took with the live index maintained
  incrementally.

Vectors are clustered (like real topic embeddings) unless `uniform` is set; uniform random
vectors in 384 dimensions are the worst case for any ANN index.
"""

import time
import uuid
from dataclasses import dataclass

import numpy as np
from sqlalchemy import insert, text
from sqlalchemy.orm import Session

from podtok_core.db import EMBEDDING_DIM, Episode, ReviewStatus, Segment, Show
from podtok_ranking.retrieval import SERVABLE_SQL, _vector_literal, nearest_segments


@dataclass
class BenchResult:
    segments: int
    queries: int
    k: int
    insert_s: float
    build_s: float
    p50_ms: float
    p95_ms: float
    max_ms: float
    recall: float
    min_recall: float
    short_results: int  # queries that returned fewer than k rows

    def report(self) -> str:
        return (
            f"{self.segments} segments, {self.queries} queries, k={self.k}\n"
            f"  insert (live index): {self.insert_s:.1f} s\n"
            f"  CREATE INDEX hnsw:   {self.build_s:.1f} s\n"
            f"  latency p50 {self.p50_ms:.1f} ms, p95 {self.p95_ms:.1f} ms, "
            f"max {self.max_ms:.1f} ms\n"
            f"  recall@{self.k}: mean {self.recall:.3f}, min {self.min_recall:.3f}; "
            f"short results: {self.short_results}"
        )


def unit_rows(x: np.ndarray) -> np.ndarray:
    return x / np.linalg.norm(x, axis=1, keepdims=True)


def make_vectors(n: int, *, uniform: bool, seed: int, clusters: int = 64) -> np.ndarray:
    rng = np.random.default_rng(seed)
    if uniform:
        return unit_rows(rng.standard_normal((n, EMBEDDING_DIM)))
    centers = unit_rows(rng.standard_normal((clusters, EMBEDDING_DIM)))
    picks = rng.integers(0, clusters, n)
    noise = rng.standard_normal((n, EMBEDDING_DIM)) / np.sqrt(EMBEDDING_DIM)
    return unit_rows(centers[picks] + 0.6 * noise)


def seed_segments(session: Session, vectors: np.ndarray) -> list[uuid.UUID]:
    show = Show(rss_url=f"https://bench.invalid/{uuid.uuid4()}.xml", title="ann-bench")
    session.add(show)
    session.flush()
    episode = Episode(
        show_id=show.id, guid=str(uuid.uuid4()), title="bench", audio_url="https://bench.invalid/a"
    )
    session.add(episode)
    session.flush()
    ids = [uuid.uuid4() for _ in range(len(vectors))]
    rows = [
        {
            "id": sid,
            "episode_id": episode.id,
            "start_ms": i * 1000,
            "end_ms": i * 1000 + 600_000,
            "duration_ms": 600_000,
            "embedding": vec.tolist(),
            "review_status": ReviewStatus.APPROVED,
            "audio_url": f"https://bench.invalid/{sid}.opus",
        }
        for i, (sid, vec) in enumerate(zip(ids, vectors, strict=True))
    ]
    for start in range(0, len(rows), 1000):
        session.execute(insert(Segment), rows[start : start + 1000])
    return ids


def exact_nearest(session: Session, vector, k: int) -> list[uuid.UUID]:
    session.execute(text("SET LOCAL enable_indexscan = off"))
    rows = session.execute(
        text(
            f"""SELECT s.id FROM segments s WHERE {SERVABLE_SQL} AND NOT s.needs_visuals
            ORDER BY s.embedding <=> CAST(:q AS vector), s.id LIMIT :k"""
        ),
        {"q": _vector_literal(vector), "k": k},
    ).all()
    session.execute(text("SET LOCAL enable_indexscan = on"))
    return [r.id for r in rows]


def run(
    session: Session,
    *,
    segments: int = 1_000,
    queries: int = 100,
    k: int = 50,
    uniform: bool = False,
    seed: int = 0,
) -> BenchResult:
    vectors = make_vectors(segments, uniform=uniform, seed=seed)
    started = time.perf_counter()
    ids = seed_segments(session, vectors)
    session.flush()
    insert_s = time.perf_counter() - started

    session.execute(
        text(
            "CREATE TEMP TABLE ann_bench_vectors ON COMMIT DROP AS "
            "SELECT embedding FROM segments WHERE id = ANY(:ids)"
        ),
        {"ids": ids},
    )
    started = time.perf_counter()
    session.execute(
        text(
            "CREATE INDEX ON ann_bench_vectors USING hnsw (embedding vector_cosine_ops) "
            "WITH (m = 16, ef_construction = 128)"
        )
    )
    build_s = time.perf_counter() - started
    session.execute(text("ANALYZE segments"))

    # Queries look like listener embeddings: near the data, not on top of a point.
    rng = np.random.default_rng(seed + 1)
    anchors = vectors[rng.integers(0, segments, queries)]
    query_vectors = unit_rows(
        anchors + 0.5 * rng.standard_normal(anchors.shape) / np.sqrt(EMBEDDING_DIM)
    )

    latencies, recalls, short = [], [], 0
    for q in query_vectors:
        started = time.perf_counter()
        got = nearest_segments(session, q, k)
        latencies.append((time.perf_counter() - started) * 1000)
        short += len(got) < k
        exact = set(exact_nearest(session, q, k))
        recalls.append(len({n.segment_id for n in got} & exact) / max(1, len(exact)))
    lat = np.array(latencies)
    return BenchResult(
        segments=segments,
        queries=queries,
        k=k,
        insert_s=insert_s,
        build_s=build_s,
        p50_ms=float(np.percentile(lat, 50)),
        p95_ms=float(np.percentile(lat, 95)),
        max_ms=float(lat.max()),
        recall=float(np.mean(recalls)),
        min_recall=float(np.min(recalls)),
        short_results=short,
    )
