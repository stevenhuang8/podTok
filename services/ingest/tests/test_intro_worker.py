import uuid
from contextlib import nullcontext

import numpy as np

from podtok_core.db import Episode, IntroStatus, ReviewStatus, Segment, Show
from podtok_ingest.intro.script import ScriptError, SegmentInfo
from podtok_ingest.intro.tts import Speech, TTSError, decoded_duration_ms
from podtok_ingest.intro.worker import INTROS, make_intro, run_batch
from podtok_ingest.storage import MemoryStore, StorageError

MS_PER_CHAR = 80  # the fake voice: 80 ms of tone per character


class FakeWriter:
    def __init__(self, topic="the founding of Airbnb", error=None):
        self.topic_text = topic
        self.error = error
        self.calls = []

    def topic(self, info, max_words):
        self.calls.append(max_words)
        if self.error:
            raise self.error
        return " ".join(self.topic_text.split()[:max_words])


class FakeSynth:
    name = "fake:voice"

    def __init__(self, error=None):
        self.error = error
        self.texts = []

    def synthesize(self, text):
        self.texts.append(text)
        if self.error:
            raise self.error
        rate = 24_000
        n = rate * len(text) * MS_PER_CHAR // 1000
        x = 0.3 * np.sin(2 * np.pi * 220 * np.arange(n) / rate)
        # Half a second of silence either side, which trimming removes (keeping 80 ms each).
        x = np.concatenate([np.zeros(rate // 2), x, np.zeros(rate // 2)]).astype(np.float32)
        return Speech(x, rate)


class FailingStore(MemoryStore):
    def put(self, key, data, content_type, metadata):
        raise StorageError("S3 put: connection refused")


def _show(db, title="How I Built This"):
    show = Show(rss_url=f"https://example.com/{uuid.uuid4()}.xml", title=title)
    db.add(show)
    db.flush()
    ep = Episode(
        show_id=show.id,
        guid=str(uuid.uuid4()),
        title="Ep",
        audio_url="https://cdn.example.com/a.mp3",
    )
    db.add(ep)
    db.flush()
    return ep


def _segment(db, ep, minutes=8, **kw):
    kw.setdefault("review_status", ReviewStatus.APPROVED)
    seg = Segment(
        episode_id=ep.id,
        start_ms=0,
        end_ms=minutes * 60_000,
        duration_ms=minutes * 60_000,
        title="Airbnb",
        topics=["business"],
        **kw,
    )
    db.add(seg)
    db.flush()
    return seg


def _run(db, writer=None, synth=None, store=None, max_ms=7_000):
    return run_batch(
        lambda: nullcontext(db),
        writer or FakeWriter(),
        synth or FakeSynth(),
        store if store is not None else MemoryStore(),
        max_ms=max_ms,
    )


def _reload(db, seg):
    db.expire_all()
    return db.get(Segment, seg.id)


def test_makes_and_stores_an_intro(db):
    seg = _segment(db, _show(db))
    store = MemoryStore()
    summary = _run(db, store=store)
    assert summary.done == [seg.id] and len(summary.seconds) == 1
    seg = _reload(db, seg)
    text = "How I Built This: the founding of Airbnb, 8 minutes."
    assert seg.intro_status is IntroStatus.DONE and seg.intro_text == text
    # 52 characters x 80 ms + 2 x 80 ms of padding left by trimming.
    assert seg.intro_duration_ms == len(text) * MS_PER_CHAR + 160
    [(key, (data, content_type, meta))] = store.objects.items()
    assert key.startswith("intros/") and key.endswith(".opus")
    assert seg.intro_audio_url == f"{store.base_url}/{key}"
    assert content_type == "audio/ogg; codecs=opus"
    assert meta["duration-ms"] == str(seg.intro_duration_ms)
    assert abs(decoded_duration_ms(data) - seg.intro_duration_ms) <= 25


def test_only_approved_segments_without_intros(db):
    ep = _show(db)
    todo = _segment(db, ep)
    _segment(db, ep, review_status=ReviewStatus.PENDING)
    _segment(db, ep, review_status=ReviewStatus.REJECTED)
    _segment(db, ep, intro_audio_url="https://x/intro.opus")
    _segment(db, ep, intro_status=IntroStatus.DONE)
    assert _run(db).done == [todo.id]


def test_long_intros_are_rewritten_shorter(db):
    writer = FakeWriter("an extremely long and winding topic phrase here")
    seg = _segment(db, _show(db, "Planet Money"))
    # normal: "Planet Money: an extremely long and winding topic, 8 minutes." (61 chars, 5 s)
    # strict: "Planet Money: an extremely long, 8 minutes." (43 chars, 3.6 s)
    _run(db, writer=writer, max_ms=4_000)
    seg = _reload(db, seg)
    assert seg.intro_text == "Planet Money: an extremely long, 8 minutes."
    assert writer.calls == [6, 3]

    seg2 = _segment(db, _show(db, "Planet Money"))
    _run(db, writer=writer, max_ms=2_800)  # only "Planet Money, 8 minutes." (2.1 s) fits
    assert _reload(db, seg2).intro_text == "Planet Money, 8 minutes."


def test_fails_when_even_the_minimal_intro_is_too_long(db):
    seg = _segment(db, _show(db))
    assert _run(db, max_ms=1_000).failed == [seg.id]
    seg = _reload(db, seg)
    assert seg.intro_status is IntroStatus.FAILED and "longer than 1000 ms" in seg.intro_error
    assert seg.intro_audio_url is None


def test_identical_scripts_share_audio(db):
    ep = _show(db)
    a, b = _segment(db, ep), _segment(db, ep)
    c = _segment(db, ep, minutes=3)
    synth, store = FakeSynth(), MemoryStore()
    _run(db, synth=synth, store=store)
    assert len(synth.texts) == 2 and len(store.objects) == 2  # a and b share one file
    a, b, c = (_reload(db, s) for s in (a, b, c))
    assert a.intro_audio_url == b.intro_audio_url != c.intro_audio_url
    assert a.intro_duration_ms == b.intro_duration_ms  # from the cached object's metadata
    # A different voice never reuses another voice's audio.
    other = FakeSynth()
    other.name = "fake:other-voice"
    d = _segment(db, ep)
    _run(db, synth=other, store=store)
    assert _reload(db, d).intro_audio_url != a.intro_audio_url


def test_topic_refusal_falls_back_to_minimal(db):
    seg = _segment(db, _show(db))
    writer = FakeWriter(error=ScriptError("declined", retryable=False))
    assert _run(db, writer=writer).done == [seg.id]
    assert _reload(db, seg).intro_text == "How I Built This, 8 minutes."


def test_retryable_errors_retry_then_fail(db):
    for error_kw in (
        {"writer": FakeWriter(error=ScriptError("overloaded", retryable=True))},
        {"synth": FakeSynth(error=TTSError("429", retryable=True))},
        {"store": FailingStore()},
    ):
        seg = _segment(db, _show(db))
        for attempt in range(1, INTROS.max_attempts + 1):
            summary = _run(db, **error_kw)
            assert _reload(db, seg).intro_attempts == attempt
        assert summary.failed == [seg.id]


def test_permanent_tts_errors_and_bugs_fail_at_once(db):
    seg = _segment(db, _show(db))
    assert _run(db, synth=FakeSynth(error=TTSError("401", retryable=False))).failed == [seg.id]
    seg2 = _segment(db, _show(db))
    assert _run(db, synth=FakeSynth(error=RuntimeError("bug"))).failed == [seg2.id]
    assert "RuntimeError" in _reload(db, seg2).intro_error


def test_too_short_audio_is_rejected():
    class Silent(FakeSynth):
        def synthesize(self, text):
            return Speech(np.zeros(24_000, np.float32), 24_000)

    info = SegmentInfo("Show", "t", [], [], 60_000)
    try:
        make_intro(info, FakeWriter(), Silent(), MemoryStore(), 7_000)
    except Exception as exc:
        assert "only 0 ms" in str(exc) and exc.retryable
    else:
        raise AssertionError("expected a failure")


def test_twenty_segments(db):
    ep = _show(db)
    segs = [_segment(db, ep, minutes=3 + i % 12) for i in range(20)]
    summary = _run(db)
    assert sorted(summary.done) == sorted(s.id for s in segs)
    for s in segs:
        s = _reload(db, s)
        assert s.intro_text.endswith(f"{s.duration_ms // 60_000} minutes.")
        assert s.intro_duration_ms <= 7_000
