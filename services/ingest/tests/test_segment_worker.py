import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from podtok_core.db import (
    Episode,
    ReviewStatus,
    Segment,
    SegmentationStatus,
    Show,
    Transcript,
    TranscriptStatus,
)
from podtok_ingest.segment.context import ContextCheckError, StartCheck
from podtok_ingest.segment.pipeline import segment_words
from podtok_ingest.segment.worker import MAX_ATTEMPTS, run_batch

FIVE_TOPICS = [("bridges", 5), ("bees", 7), ("jazz", 8), ("taxes", 6), ("space", 4)]


class FakeChecker:
    """Accepts every opening unless told otherwise. `decide(opening)` -> StartCheck."""

    name = "fake"

    def __init__(self, decide=None, error=None):
        self.decide = decide
        self.error = error
        self.openings = []

    def check(self, opening):
        self.openings.append(opening)
        if self.error:
            raise self.error
        if self.decide:
            return self.decide(opening)
        return StartCheck(0, "ok", f"Title {len(self.openings)}")


# --- pipeline (no database) ----------------------------------------------------------


def test_pipeline_produces_titled_segments(make_words, topic_embedder):
    checker = FakeChecker()
    result = segment_words(make_words(FIVE_TOPICS), topic_embedder, checker)
    assert len(result.segments) == 5
    assert [s.title for s in result.segments] == [f"Title {i}" for i in range(1, 6)]
    assert all(180_000 <= s.duration_ms <= 900_000 for s in result.segments)
    assert topic_embedder.calls == 1  # one embedding pass per episode
    assert checker.openings[0].before == []
    assert checker.openings[1].before  # sees the sentences before the cut
    assert len(checker.openings[1].sentences) == 3
    assert checker.openings[1].preview


def test_pipeline_moves_start_or_rejects(make_words, topic_embedder):
    def decide(opening):
        n = len(decide.seen)
        decide.seen.append(opening)
        if n == 1:
            return StartCheck(2, "first two refer back", "Moved")
        if n == 2:
            return StartCheck(None, "depends on earlier context", None)
        return StartCheck(0, "ok", None)

    decide.seen = []
    words = make_words(FIVE_TOPICS)
    result = segment_words(words, topic_embedder, FakeChecker(decide))
    assert len(result.segments) == 4
    moved = result.segments[1]
    assert moved.shifted_by == 2 and moved.title == "Moved"
    assert [r.reason for r in result.rejected] == ["depends on earlier context"]
    # A missing title falls back to the opening sentence.
    assert result.segments[0].title.startswith("Steel")


def test_pipeline_rejects_if_moving_the_start_leaves_too_little(make_words, topic_embedder):
    words = make_words([("bridges", 3.05), ("bees", 6)])  # 3.05 min: just over the minimum
    result = segment_words(
        words,
        topic_embedder,
        FakeChecker(
            lambda o: StartCheck(2, "skip two", "t") if not o.before else StartCheck(0, "", "t")
        ),
    )
    assert any("too short" in r.reason for r in result.rejected)


def test_pipeline_short_episode_needs_no_calls(make_words, topic_embedder):
    checker = FakeChecker()
    result = segment_words(make_words([("bees", 2)]), topic_embedder, checker)
    assert result.segments == [] and checker.openings == [] and topic_embedder.calls == 0


# --- worker (real Postgres) ----------------------------------------------------------


@pytest.fixture
def show(db):
    s = Show(
        rss_url=f"https://example.com/{uuid.uuid4()}.xml",
        title="S",
        rights_allows_segmentation=True,
    )
    db.add(s)
    db.flush()
    return s


def _episode(db, show, words, *, status=TranscriptStatus.DONE, days_ago=0, **kw):
    ep = Episode(
        show_id=show.id,
        guid=str(uuid.uuid4()),
        title="Ep",
        audio_url="https://cdn.example.com/a.mp3",
        published_at=datetime.now(UTC) - timedelta(days=days_ago),
        transcript_status=status,
        **kw,
    )
    db.add(ep)
    db.flush()
    if words is not None:
        db.add(Transcript(episode_id=ep.id, words=words, language="en", engine="fake"))
        db.flush()
    return ep


def _run(db, embedder, checker, **kw):
    return run_batch(lambda: nullcontext(db), embedder, checker, **kw)


def _reload(db, ep):
    db.expire_all()
    return db.get(Episode, ep.id)


def _segments(db, ep):
    return db.scalars(
        select(Segment).where(Segment.episode_id == ep.id).order_by(Segment.start_ms)
    ).all()


def test_worker_stores_segments(db, show, make_words, topic_embedder):
    ep = _episode(db, show, make_words(FIVE_TOPICS))
    summary = _run(db, topic_embedder, FakeChecker())
    assert summary.done == [ep.id] and summary.segments == 5
    ep = _reload(db, ep)
    assert ep.segment_status is SegmentationStatus.DONE and ep.segment_attempts == 1
    segs = _segments(db, ep)
    assert len(segs) == 5
    assert all(s.review_status is ReviewStatus.PENDING for s in segs)
    assert all(s.duration_ms == s.end_ms - s.start_ms for s in segs)
    assert segs[0].title == "Title 1"


def test_worker_only_takes_transcribed_episodes_with_rights(db, show, make_words, topic_embedder):
    words = make_words(FIVE_TOPICS)
    ready = _episode(db, show, words)
    _episode(db, show, None, status=TranscriptStatus.PENDING)
    _episode(db, show, words, segment_status=SegmentationStatus.DONE)
    blocked = Show(
        rss_url=f"https://example.com/{uuid.uuid4()}.xml",
        title="B",
        rights_allows_segmentation=False,
    )
    db.add(blocked)
    db.flush()
    _episode(db, blocked, words)
    assert _run(db, topic_embedder, FakeChecker()).done == [ready.id]


def test_short_episode_is_done_with_no_segments(db, show, make_words, topic_embedder):
    ep = _episode(db, show, make_words([("bees", 2)]))
    assert _run(db, topic_embedder, FakeChecker()).done == [ep.id]
    assert _reload(db, ep).segment_status is SegmentationStatus.DONE
    assert _segments(db, ep) == []
    assert _run(db, topic_embedder, FakeChecker()).done == []  # not picked up again


def test_retryable_check_errors_retry_then_fail(db, show, make_words, topic_embedder):
    ep = _episode(db, show, make_words(FIVE_TOPICS))
    err = ContextCheckError("Claude API: overloaded", retryable=True)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        summary = _run(db, topic_embedder, FakeChecker(error=err))
        ep = _reload(db, ep)
        assert ep.segment_attempts == attempt
        if attempt < MAX_ATTEMPTS:
            assert summary.retrying == [ep.id] and ep.segment_status is SegmentationStatus.PENDING
    assert summary.failed == [ep.id]
    assert ep.segment_status is SegmentationStatus.FAILED
    assert ep.segment_error == "Claude API: overloaded"
    assert _segments(db, ep) == []


def test_unexpected_errors_fail_immediately(db, show, make_words, topic_embedder):
    ep = _episode(db, show, make_words(FIVE_TOPICS))
    summary = _run(db, topic_embedder, FakeChecker(error=RuntimeError("bug")))
    assert summary.failed == [ep.id]
    assert _reload(db, ep).segment_status is SegmentationStatus.FAILED


def test_stale_processing_is_reclaimed(db, show, make_words, topic_embedder):
    ep = _episode(db, show, make_words(FIVE_TOPICS), segment_status=SegmentationStatus.PROCESSING)
    db.execute(
        update(Episode)
        .where(Episode.id == ep.id)
        .values(segment_started_at=datetime.now(UTC) - timedelta(hours=2), segment_attempts=1)
    )
    assert _run(db, topic_embedder, FakeChecker()).done == [ep.id]


def test_rerun_replaces_segments(db, show, make_words, topic_embedder):
    ep = _episode(db, show, make_words(FIVE_TOPICS))
    _run(db, topic_embedder, FakeChecker())
    db.execute(
        update(Episode)
        .where(Episode.id == ep.id)
        .values(segment_status=SegmentationStatus.PENDING, segment_attempts=0)
    )
    reject_all = FakeChecker(lambda o: StartCheck(None, "no", None))
    _run(db, topic_embedder, reject_all)
    assert _segments(db, ep) == []


def test_single_episode_option(db, show, make_words, topic_embedder):
    words = make_words(FIVE_TOPICS)
    _episode(db, show, words, days_ago=0)
    older = _episode(db, show, words, days_ago=5)
    assert _run(db, topic_embedder, FakeChecker(), episode_id=older.id).done == [older.id]
