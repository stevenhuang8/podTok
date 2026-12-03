import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, update

from podtok_core.db import Episode, Show, Transcript, TranscriptStatus
from podtok_ingest.cli import main
from podtok_ingest.transcribe.base import AudioSource, TranscriptionError, TranscriptResult
from podtok_ingest.transcribe.deepgram import RemoteFetchError
from podtok_ingest.transcribe.worker import MAX_ATTEMPTS, claim_batch, run_batch

WORDS = [
    {"word": "Hello", "start_ms": 0, "end_ms": 300, "speaker": "S1"},
    {"word": "world.", "start_ms": 300, "end_ms": 700, "speaker": "S1"},
]


class FakeTranscriber:
    name = "fake"

    def __init__(self, outcomes=None, needs_local_file=False):
        self.outcomes = list(outcomes or [])  # per call: Exception to raise, or words
        self.needs_local_file = needs_local_file
        self.sources: list[AudioSource] = []

    def transcribe(self, audio: AudioSource) -> TranscriptResult:
        self.sources.append(audio)
        if audio.path is not None:
            assert audio.path.read_bytes() == b"MP3DATA"
        outcome = self.outcomes.pop(0) if self.outcomes else WORDS
        if isinstance(outcome, Exception):
            raise outcome
        return TranscriptResult(words=outcome, language="en", engine="fake:1")


@pytest.fixture
def audio_client():
    """HTTP client serving every audio URL as a small file (404 for /missing)."""

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/missing.mp3"):
            return httpx.Response(404)
        return httpx.Response(200, content=b"MP3DATA")

    return httpx.Client(transport=httpx.MockTransport(serve))


def _show(db, rights=True) -> Show:
    show = Show(
        rss_url=f"https://example.com/{uuid.uuid4()}.xml",
        title="Show",
        rights_allows_segmentation=rights,
    )
    db.add(show)
    db.flush()
    return show


def _episode(db, show, *, days_ago=0, path="ep.mp3", **kw) -> Episode:
    ep = Episode(
        show_id=show.id,
        guid=str(uuid.uuid4()),
        title="Ep",
        audio_url=f"https://cdn.example.com/{uuid.uuid4()}/{path}",
        published_at=datetime.now(UTC) - timedelta(days=days_ago),
        **kw,
    )
    db.add(ep)
    db.flush()
    return ep


def _run(db, transcriber, client, limit=10):
    return run_batch(lambda: nullcontext(db), transcriber, client, limit=limit)


def _reload(db, ep) -> Episode:
    db.expire_all()
    return db.get(Episode, ep.id)


def test_transcribes_pending_episodes(db, audio_client):
    show = _show(db)
    ep = _episode(db, show)
    stt = FakeTranscriber()
    summary = _run(db, stt, audio_client)

    assert summary.done == [ep.id]
    ep = _reload(db, ep)
    assert ep.transcript_status is TranscriptStatus.DONE
    assert ep.transcript_attempts == 1
    assert ep.transcript_error is None
    transcript = db.get(Transcript, ep.id)
    assert transcript.words == WORDS
    assert transcript.language == "en"
    assert transcript.engine == "fake:1"
    assert stt.sources == [AudioSource(ep.audio_url)]  # URL backend: no download


def test_local_backends_get_a_downloaded_file(db, audio_client):
    ep = _episode(db, _show(db))
    stt = FakeTranscriber(needs_local_file=True)
    _run(db, stt, audio_client)
    (source,) = stt.sources
    assert source.path is not None and source.path.suffix == ".mp3"
    assert not source.path.exists()  # temp file cleaned up
    assert _reload(db, ep).transcript_status is TranscriptStatus.DONE


def test_remote_fetch_failure_falls_back_to_upload(db, audio_client):
    ep = _episode(db, _show(db))
    stt = FakeTranscriber([RemoteFetchError("403 from host"), WORDS])
    assert _run(db, stt, audio_client).done == [ep.id]
    assert [s.path is not None for s in stt.sources] == [False, True]


def test_skips_shows_without_rights_and_finished_episodes(db, audio_client):
    allowed = _show(db)
    blocked = _show(db, rights=False)
    pending = _episode(db, allowed)
    _episode(db, blocked)
    _episode(db, allowed, transcript_status=TranscriptStatus.DONE)
    _episode(db, allowed, transcript_status=TranscriptStatus.FAILED)
    assert _run(db, FakeTranscriber(), audio_client).done == [pending.id]


def test_newest_first_and_limit(db, audio_client):
    show = _show(db)
    old = _episode(db, show, days_ago=30)
    new = _episode(db, show, days_ago=1)
    assert _run(db, FakeTranscriber(), audio_client, limit=1).done == [new.id]
    assert _reload(db, old).transcript_status is TranscriptStatus.PENDING


def test_retryable_errors_retry_then_fail(db, audio_client):
    ep = _episode(db, _show(db))
    flaky = TranscriptionError("Deepgram returned 503", retryable=True)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        summary = _run(db, FakeTranscriber([flaky]), audio_client)
        ep = _reload(db, ep)
        assert ep.transcript_attempts == attempt
        assert ep.transcript_error == "Deepgram returned 503"
        if attempt < MAX_ATTEMPTS:
            assert summary.retrying == [ep.id]
            assert ep.transcript_status is TranscriptStatus.PENDING
    assert summary.failed == [ep.id]
    assert ep.transcript_status is TranscriptStatus.FAILED
    # Never picked up again.
    assert _run(db, FakeTranscriber(), audio_client).done == []


@pytest.mark.parametrize(
    "outcome",
    [
        TranscriptionError("Unsupported audio format", retryable=False),
        [],  # no speech
        RuntimeError("bug in a backend"),
    ],
    ids=["permanent-error", "no-words", "unexpected-exception"],
)
def test_permanent_failures(db, audio_client, outcome):
    ep = _episode(db, _show(db))
    summary = _run(db, FakeTranscriber([outcome]), audio_client)
    assert summary.failed == [ep.id]
    ep = _reload(db, ep)
    assert ep.transcript_status is TranscriptStatus.FAILED
    assert ep.transcript_error


def test_audio_download_errors(db, audio_client):
    missing = _episode(db, _show(db), path="missing.mp3")
    summary = _run(db, FakeTranscriber(needs_local_file=True), audio_client)
    assert summary.failed == [missing.id]
    assert "404" in _reload(db, missing).transcript_error


def test_stale_processing_is_reclaimed(db, audio_client):
    show = _show(db)
    crashed = _episode(db, show, transcript_status=TranscriptStatus.PROCESSING)
    running = _episode(db, show, transcript_status=TranscriptStatus.PROCESSING)
    exhausted = _episode(db, show, transcript_status=TranscriptStatus.PROCESSING)
    long_ago = datetime.now(UTC) - timedelta(hours=7)
    db.execute(
        update(Episode)
        .where(Episode.id.in_([crashed.id, exhausted.id]))
        .values(transcript_started_at=long_ago, transcript_attempts=1)
    )
    db.execute(
        update(Episode).where(Episode.id == exhausted.id).values(transcript_attempts=MAX_ATTEMPTS)
    )
    db.execute(
        update(Episode)
        .where(Episode.id == running.id)
        .values(transcript_started_at=datetime.now(UTC))
    )

    summary = _run(db, FakeTranscriber(), audio_client)
    assert summary.done == [crashed.id]
    assert _reload(db, crashed).transcript_attempts == 2
    assert _reload(db, running).transcript_status is TranscriptStatus.PROCESSING
    assert _reload(db, exhausted).transcript_status is TranscriptStatus.FAILED


def test_retranscribing_replaces_the_transcript(db, audio_client):
    ep = _episode(db, _show(db))
    _run(db, FakeTranscriber(), audio_client)
    db.execute(
        update(Episode)
        .where(Episode.id == ep.id)
        .values(transcript_status=TranscriptStatus.PENDING, transcript_attempts=0)
    )
    other = [{"word": "Hi.", "start_ms": 0, "end_ms": 200, "speaker": None}]
    _run(db, FakeTranscriber([other]), audio_client)
    db.expire_all()
    assert db.get(Transcript, ep.id).words == other
    assert len(db.scalars(select(Transcript).where(Transcript.episode_id == ep.id)).all()) == 1


def test_claimed_episodes_are_not_claimed_twice(db):
    show = _show(db)
    a, b = _episode(db, show, days_ago=1), _episode(db, show, days_ago=2)
    first = claim_batch(db, 1)
    second = claim_batch(db, 5)
    assert [c.episode_id for c in first] == [a.id]
    assert [c.episode_id for c in second] == [b.id]


def test_cli_transcribe_reports_missing_key(monkeypatch, capsys):
    monkeypatch.setenv("DEEPGRAM_API_KEY", "")
    from podtok_core.config import get_settings

    get_settings.cache_clear()
    try:
        assert main(["transcribe", "--backend", "deepgram"]) == 2
    finally:
        get_settings.cache_clear()
