import uuid

import numpy as np
import pytest
from sqlalchemy import insert, text

from podtok_core.db import EMBEDDING_DIM, Episode, ReviewStatus, Segment, SegmentPool, Show
from podtok_ranking import bench
from podtok_ranking.retrieval import explain_nearest, nearest_segments, reindex


def unit(v):
    v = np.asarray(v, dtype=float)
    return v / np.linalg.norm(v)


def near(base, scale, rng):
    """A unit vector close to `base` (smaller scale = closer)."""
    return unit(base + scale * rng.standard_normal(EMBEDDING_DIM) / np.sqrt(EMBEDDING_DIM))


@pytest.fixture
def episode(db):
    show = Show(rss_url=f"https://example.com/{uuid.uuid4()}.xml", title="S")
    db.add(show)
    db.flush()
    ep = Episode(show_id=show.id, guid=str(uuid.uuid4()), title="E", audio_url="https://x/a.mp3")
    db.add(ep)
    db.flush()
    return ep


@pytest.fixture
def add(db, episode):
    counter = iter(range(10**6))

    def _add(vector, *, servable=True, **kw):
        sid = uuid.uuid4()
        i = next(counter)
        values = {
            "id": sid,
            "episode_id": episode.id,
            "start_ms": i * 1000,
            "end_ms": i * 1000 + 300_000,
            "duration_ms": 300_000,
            "embedding": list(map(float, vector)),
            "review_status": ReviewStatus.APPROVED if servable else ReviewStatus.PENDING,
            "audio_url": f"https://x/{sid}.opus" if servable else None,
        }
        values.update(kw)
        db.execute(insert(Segment), [values])
        return sid

    return _add


@pytest.fixture
def query():
    return unit(np.random.default_rng(42).standard_normal(EMBEDDING_DIM))


def test_nearest_first_with_cosine_distance(db, add, query):
    rng = np.random.default_rng(0)
    vectors = {}
    for scale in (0.1, 0.5, 1.0, 3.0):
        v = near(query, scale, rng)
        vectors[add(v)] = v
    got = nearest_segments(db, query, k=10)
    assert [n.segment_id for n in got] == list(vectors)  # added nearest first
    assert [n.distance for n in got] == sorted(n.distance for n in got)
    for n in got:
        assert n.distance == pytest.approx(
            1 - float(np.dot(query, vectors[n.segment_id])), abs=1e-5
        )
        assert n.similarity == pytest.approx(1 - n.distance)


def test_only_servable_segments(db, add, query):
    rng = np.random.default_rng(1)
    ok = add(near(query, 0.5, rng))
    add(near(query, 0.1, rng), servable=False)  # pending
    add(near(query, 0.1, rng), review_status=ReviewStatus.REJECTED, audio_url="https://x/r")
    add(near(query, 0.1, rng), audio_url=None)  # approved, audio not published yet
    add(near(query, 0.1, rng), needs_visuals=True)
    add(near(query, 0.1, rng), embedding=None)
    assert [n.segment_id for n in nearest_segments(db, query, k=10)] == [ok]


def test_listener_filters(db, add, query):
    rng = np.random.default_rng(2)
    clean = add(near(query, 0.5, rng))
    explicit = add(near(query, 0.2, rng), explicit=True)
    heard = add(near(query, 0.1, rng))
    main = add(near(query, 0.3, rng), pool=SegmentPool.MAIN)
    assert {n.segment_id for n in nearest_segments(db, query)} == {clean, explicit, heard, main}
    got = nearest_segments(db, query, family_mode=True, exclude_ids=[heard])
    assert {n.segment_id for n in got} == {clean, main}
    got = nearest_segments(db, query, pools=[SegmentPool.MAIN])
    assert [n.segment_id for n in got] == [main]
    assert nearest_segments(db, query, k=0) == []


def test_full_limit_despite_many_filtered_neighbours(db, add, query):
    """The plain spec query loses rows when filters remove candidates: an HNSW scan only
    returns ef_search rows (40 by default) before filtering. The partial index keeps
    unservable segments out of the graph; the iterative scan covers listener filters."""
    rng = np.random.default_rng(3)
    for _ in range(300):
        add(near(query, 0.05, rng), servable=False)  # unservable crowd right at the query
    for _ in range(300):
        add(near(query, 0.2, rng), explicit=True)  # filtered out in family mode
    keep = {add(near(query, 2.0, rng)) for _ in range(80)}
    db.execute(text("ANALYZE segments"))
    # Make sure the HNSW path is what's tested (rolled back after the test).
    db.execute(text("SET LOCAL enable_seqscan = off"))
    db.execute(text("DROP INDEX ix_segments_review_status_pool"))
    assert "ix_segments_embedding_servable_hnsw" in explain_nearest(db, query)
    got = nearest_segments(db, query, k=50, family_mode=True)
    assert len(got) == 50 and {n.segment_id for n in got} <= keep


def test_queries_use_the_partial_index(db, add, query):
    rng = np.random.default_rng(4)
    for _ in range(200):
        add(near(query, 1.0, rng))
    db.execute(text("ANALYZE segments"))
    # Small tables may legitimately use another plan; rule those out to check that the
    # query's predicate lets Postgres use the partial index at all.
    db.execute(text("SET LOCAL enable_seqscan = off"))
    db.execute(text("DROP INDEX ix_segments_review_status_pool"))  # rolled back after the test
    assert "ix_segments_embedding_servable_hnsw" in explain_nearest(db, query)


def test_benchmark_on_1000_segments(db):
    result = bench.run(db, segments=1_000, queries=30, k=50)
    assert result.short_results == 0
    assert result.recall > 0.9
    assert result.p95_ms < 50
    assert "recall@50" in result.report()


def test_reindex(migrated_engine):
    reindex(migrated_engine)  # REINDEX CONCURRENTLY needs autocommit; must not raise
