import io
import uuid
import wave
from contextlib import nullcontext
from pathlib import Path

import httpx
import numpy as np
import pytest

from podtok_core.db import AudioStatus, Episode, ReviewStatus, Segment, Show
from podtok_ingest.publish.transcode import measure
from podtok_ingest.publish.worker import PUBLISH, object_key, run_batch
from podtok_ingest.storage import MemoryStore, StorageError


def _wav_bytes(seconds=30, amplitude=0.1, rate=22_050):
    """Speech-like voiced audio (see test_publish_transcode.speechlike)."""
    t = np.arange(seconds * rate) / rate
    phase = 2 * np.pi * np.cumsum(140 + 20 * np.sin(2 * np.pi * 0.5 * t)) / rate
    x = sum(np.sin(k * phase) / k for k in range(1, 12))
    x = x * np.clip(np.sin(2 * np.pi * 3.5 * t), 0, None) ** 0.5 * ((t % 2.0) < 1.6)
    x = amplitude * x / np.abs(x).max()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes((x * 32767).astype("<i2").tobytes())
    return buf.getvalue()


@pytest.fixture
def audio():
    """HTTP client serving speech-like WAVs (404 for /missing, junk for /junk, 503 /busy)."""
    data, silent = _wav_bytes(), _wav_bytes(amplitude=0.0)
    requests = []

    def serve(request):
        requests.append(request)
        path = request.url.path
        if path.endswith("/missing.wav"):
            return httpx.Response(404)
        if path.endswith("/busy.wav"):
            return httpx.Response(503)
        if path.endswith("/junk.wav"):
            return httpx.Response(200, content=b"not audio" * 500)
        return httpx.Response(200, content=silent if path.endswith("/silent.wav") else data)

    client = httpx.Client(transport=httpx.MockTransport(serve))
    client.requests = requests
    return client


class FailingStore(MemoryStore):
    def put(self, key, data, content_type, metadata):
        raise StorageError("S3 put: connection refused")


def _episode(db, path="ep.wav"):
    show = Show(rss_url=f"https://example.com/{uuid.uuid4()}.xml", title="S")
    db.add(show)
    db.flush()
    ep = Episode(
        show_id=show.id,
        guid=str(uuid.uuid4()),
        title="Ep",
        audio_url=f"https://cdn.example.com/{uuid.uuid4()}/{path}",
    )
    db.add(ep)
    db.flush()
    return ep


def _segment(db, ep, start_ms=2_000, end_ms=12_000, **kw):
    kw.setdefault("review_status", ReviewStatus.APPROVED)
    seg = Segment(
        episode_id=ep.id, start_ms=start_ms, end_ms=end_ms, duration_ms=end_ms - start_ms, **kw
    )
    db.add(seg)
    db.flush()
    return seg


def _run(db, client, store=None):
    return run_batch(lambda: nullcontext(db), client, store if store is not None else MemoryStore())


def _reload(db, seg):
    db.expire_all()
    return db.get(Segment, seg.id)


def test_publishes_segments(db, audio, tmp_path):
    ep = _episode(db)
    a, b = _segment(db, ep), _segment(db, ep, 15_000, 28_000)
    store = MemoryStore()
    summary = _run(db, audio, store)
    assert sorted(summary.done) == sorted([a.id, b.id])
    assert len(audio.requests) == 1  # the episode is downloaded once
    assert summary.audio_seconds == pytest.approx(23.0)
    assert summary.realtime_factor < 0.5

    a = _reload(db, a)
    assert a.audio_status is AudioStatus.DONE and a.audio_error is None
    assert a.audio_url == store.url(object_key(a.id)) == f"{store.base_url}/segments/{a.id}.opus"
    data, content_type, meta = store.objects[object_key(a.id)]
    assert content_type == "audio/ogg; codecs=opus"
    assert meta["duration-ms"] == "10000"
    path = Path(tmp_path / "a.opus")
    path.write_bytes(data)
    assert measure(path).integrated_lufs == a.audio_loudness_lufs
    assert abs(a.audio_loudness_lufs + 16) <= 1


def test_only_approved_segments_without_audio(db, audio):
    ep = _episode(db)
    todo = _segment(db, ep)
    _segment(db, ep, review_status=ReviewStatus.PENDING)
    _segment(db, ep, review_status=ReviewStatus.REJECTED)
    _segment(db, ep, audio_url="https://x/seg.opus")
    _segment(db, ep, audio_status=AudioStatus.FAILED)
    assert _run(db, audio).done == [todo.id]


def test_download_errors(db, audio):
    gone = _segment(db, _episode(db, "missing.wav"))
    busy = _segment(db, _episode(db, "busy.wav"))
    summary = _run(db, audio)
    assert summary.failed == [gone.id] and summary.retrying == [busy.id]
    assert "404" in _reload(db, gone).audio_error


def test_bad_audio_fails_at_once(db, audio):
    junk = _segment(db, _episode(db, "junk.wav"))
    silent = _segment(db, _episode(db, "silent.wav"))
    past_end = _segment(db, _episode(db), 60_000, 70_000)
    summary = _run(db, audio)
    assert sorted(summary.failed) == sorted([junk.id, silent.id, past_end.id])
    assert "silent" in _reload(db, silent).audio_error
    assert "no audio" in _reload(db, past_end).audio_error


def test_storage_errors_retry_then_fail(db, audio):
    seg = _segment(db, _episode(db))
    for attempt in range(1, PUBLISH.max_attempts + 1):
        summary = _run(db, audio, FailingStore())
        assert _reload(db, seg).audio_attempts == attempt
    assert summary.failed == [seg.id]
    seg = _reload(db, seg)
    assert seg.audio_status is AudioStatus.FAILED and seg.audio_url is None


def test_ten_segments_across_episodes(db, audio):
    segs = []
    for _ in range(5):
        ep = _episode(db)
        segs += [_segment(db, ep, 1_000, 9_000), _segment(db, ep, 10_000, 25_000)]
    store = MemoryStore()
    summary = _run(db, audio, store)
    assert sorted(summary.done) == sorted(s.id for s in segs)
    assert len(audio.requests) == 5 and len(store.objects) == 10
    for s in segs:
        assert abs(_reload(db, s).audio_loudness_lufs + 16) <= 1
