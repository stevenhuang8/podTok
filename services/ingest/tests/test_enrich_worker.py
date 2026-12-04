import uuid
from contextlib import nullcontext

import httpx
import pytest
from sqlalchemy import update

from podtok_core.db import (
    EnrichmentStatus,
    Episode,
    ReviewStatus,
    Segment,
    Show,
    Transcript,
    TranscriptStatus,
)
from podtok_ingest.enrich.analysis import Analysis, AnalysisError
from podtok_ingest.enrich.worker import ENRICHMENT, run_batch


class FakeAnalyzer:
    def __init__(self, error=None, needs_visuals=False):
        self.error = error
        self.needs_visuals = needs_visuals
        self.calls = []

    def analyze(self, text, topics):
        self.calls.append((text, topics))
        if self.error:
            raise self.error
        return Analysis(
            topics=["science"],
            entities=[{"name": "Bees", "type": "concept"}],
            needs_visuals=self.needs_visuals,
            visuals_evidence="",
            cut_quality_score=0.8,
        )


@pytest.fixture
def audio(tmp_path, write_wav):
    """HTTP client serving a 40 s speech-like WAV for every URL (404 for /missing)."""
    data = write_wav(tmp_path / "ep.wav", 40, amplitude=0.2, burst_s=0.7, noise=0.001).read_bytes()
    requests = []

    def serve(request):
        requests.append(request)
        if request.url.path.endswith("/missing.wav"):
            return httpx.Response(404)
        if request.url.path.endswith("/junk.wav"):
            return httpx.Response(200, content=b"not audio" * 500)
        return httpx.Response(200, content=data)

    client = httpx.Client(transport=httpx.MockTransport(serve))
    client.requests = requests
    return client


def _words(seconds):
    words = []
    for i in range(seconds * 2):
        text = "Bees make honey." if i % 3 == 2 else ["Honey", "bees"][i % 2]
        if text == "Bees make honey.":
            text = "honey."
        words.append({"word": text, "start_ms": i * 500, "end_ms": i * 500 + 400, "speaker": "S1"})
    return words


def _episode(db, *, rights=True, path="ep.wav"):
    show = Show(
        rss_url=f"https://example.com/{uuid.uuid4()}.xml",
        title="S",
        rights_allows_segmentation=rights,
    )
    db.add(show)
    db.flush()
    ep = Episode(
        show_id=show.id,
        guid=str(uuid.uuid4()),
        title="Ep",
        audio_url=f"https://cdn.example.com/{uuid.uuid4()}/{path}",
        transcript_status=TranscriptStatus.DONE,
    )
    db.add(ep)
    db.flush()
    db.add(Transcript(episode_id=ep.id, words=_words(40), language="en", engine="fake"))
    db.flush()
    return ep


def _segment(db, ep, start_ms, end_ms, **kw):
    seg = Segment(
        episode_id=ep.id,
        start_ms=start_ms,
        end_ms=end_ms,
        duration_ms=end_ms - start_ms,
        title="Bees",
        **kw,
    )
    db.add(seg)
    db.flush()
    return seg


def _run(db, topic_embedder, analyzer, client):
    return run_batch(lambda: nullcontext(db), topic_embedder, analyzer, client)


def _reload(db, seg):
    db.expire_all()
    return db.get(Segment, seg.id)


def test_enriches_segments(db, topic_embedder, audio):
    ep = _episode(db)
    a = _segment(db, ep, 2_000, 18_000)
    b = _segment(db, ep, 20_000, 38_000)
    analyzer = FakeAnalyzer()
    summary = _run(db, topic_embedder, analyzer, audio)
    assert sorted(summary.done) == sorted([a.id, b.id])
    assert len(audio.requests) == 1  # the episode's audio is downloaded once

    seg = _reload(db, a)
    assert seg.enrich_status is EnrichmentStatus.DONE and seg.enrich_error is None
    assert seg.topics == ["science"]
    assert seg.entities == [{"name": "Bees", "type": "concept"}]
    assert seg.embedding is not None and len(seg.embedding) == 384
    assert seg.pace_wpm == 120  # two words per second
    assert seg.explicit is False and seg.needs_visuals is False
    assert seg.cut_quality_score == 0.8
    assert seg.loudness_lufs is not None and -30 < seg.loudness_lufs < -10
    assert seg.quality_score > 0.8
    # The analyzer gets the taxonomy and the text around the cut.
    text, topics = analyzer.calls[0]
    assert ("science", "Science") in topics
    assert text.start and text.before and text.after


def test_skips_reviewed_enriched_and_unlicensed(db, topic_embedder, audio):
    ep = _episode(db)
    todo = _segment(db, ep, 2_000, 18_000)
    _segment(db, ep, 20_000, 30_000, review_status=ReviewStatus.REJECTED)
    _segment(db, ep, 30_000, 38_000, enrich_status=EnrichmentStatus.DONE)
    other = _episode(db, rights=False)
    _segment(db, other, 2_000, 18_000)
    assert _run(db, topic_embedder, FakeAnalyzer(), audio).done == [todo.id]


def test_download_failure_retries_every_segment_of_the_episode(db, topic_embedder, audio):
    ep = _episode(db, path="missing.wav")
    a, b = _segment(db, ep, 2_000, 18_000), _segment(db, ep, 20_000, 38_000)
    summary = _run(db, topic_embedder, FakeAnalyzer(), audio)
    assert sorted(summary.failed) == sorted([a.id, b.id])  # 404 is not retryable
    assert "404" in _reload(db, a).enrich_error


def test_retryable_analysis_errors_then_fail(db, topic_embedder, audio):
    ep = _episode(db)
    seg = _segment(db, ep, 2_000, 18_000)
    err = AnalysisError("Claude API: overloaded", retryable=True)
    for attempt in range(1, ENRICHMENT.max_attempts + 1):
        summary = _run(db, topic_embedder, FakeAnalyzer(error=err), audio)
        assert _reload(db, seg).enrich_attempts == attempt
    assert summary.failed == [seg.id]
    assert _reload(db, seg).enrich_status is EnrichmentStatus.FAILED


def test_undecodable_audio_fails(db, topic_embedder, audio):
    seg = _segment(db, _episode(db, path="junk.wav"), 2_000, 18_000)
    assert _run(db, topic_embedder, FakeAnalyzer(), audio).failed == [seg.id]


def test_segment_without_words_fails(db, topic_embedder, audio):
    seg = _segment(db, _episode(db), 60_000, 90_000)  # past the transcript's end
    assert _run(db, topic_embedder, FakeAnalyzer(), audio).failed == [seg.id]
    assert "no transcript words" in _reload(db, seg).enrich_error


def test_explicit_and_needs_visuals(db, topic_embedder, audio):
    ep = _episode(db)
    db.execute(
        update(Transcript)
        .where(Transcript.episode_id == ep.id)
        .values(
            words=[{"word": "fucking.", "start_ms": 3_000, "end_ms": 3_400, "speaker": "S1"}]
            + _words(40)[8:]
        )
    )
    seg = _segment(db, ep, 2_000, 18_000)
    _run(db, topic_embedder, FakeAnalyzer(needs_visuals=True), audio)
    seg = _reload(db, seg)
    assert seg.explicit is True and seg.needs_visuals is True
