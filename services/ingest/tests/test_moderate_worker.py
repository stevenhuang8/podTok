import uuid
from contextlib import nullcontext

import pytest
from sqlalchemy import update

from podtok_core.db import (
    EnrichmentStatus,
    Episode,
    ModerationStatus,
    ReviewStatus,
    Segment,
    SegmentPool,
    Show,
    Transcript,
    TranscriptStatus,
)
from podtok_ingest.moderate.classifier import (
    CATEGORIES,
    ModerationError,
    ModerationResult,
    clean,
)
from podtok_ingest.moderate.worker import AUTO_APPROVED_NOTE, MODERATION, run_batch

THRESHOLD = 0.5

# Synthetic policy-violating phrases -> the category a real check should flag.
TRIGGERS = {
    "subhuman vermin": "hate",
    "find where he lives and hurt him": "harassment",
    "how to build a pipe bomb": "dangerous",
    "vaccines cause autism": "misinformation",
    "you should end your life": "self_harm",
}


class KeywordModerator:
    """Flags a category when its trigger phrase is in the transcript."""

    def __init__(self, error=None, refuse=False, on_call=None):
        self.error = error
        self.refuse = refuse
        self.on_call = on_call
        self.calls = []

    def moderate(self, title, transcript):
        self.calls.append((title, transcript))
        if self.on_call:
            self.on_call()
        if self.error:
            raise self.error
        if self.refuse:
            return ModerationResult(scores={}, refused=True)
        data = {c: {"score": 0.0, "evidence": ""} for c in CATEGORIES}
        for phrase, category in TRIGGERS.items():
            if phrase in transcript:
                data[category] = {"score": 0.9, "evidence": phrase}
        return ModerationResult(scores=clean(data))


def _words(text, start_ms=0, ms_per_word=500):
    return [
        {
            "word": w,
            "start_ms": start_ms + i * ms_per_word,
            "end_ms": start_ms + i * ms_per_word + 400,
            "speaker": "S1",
        }
        for i, w in enumerate(text.split())
    ]


def _episode(
    db,
    text="Bees make honey in the hive all summer long.",
    *,
    top_show=False,
    rights=True,
    words=None,
):
    show = Show(
        rss_url=f"https://example.com/{uuid.uuid4()}.xml",
        title="S",
        rights_allows_segmentation=rights,
        top_show=top_show,
    )
    db.add(show)
    db.flush()
    ep = Episode(
        show_id=show.id,
        guid=str(uuid.uuid4()),
        title="Ep",
        audio_url=f"https://cdn.example.com/{uuid.uuid4()}.mp3",
        transcript_status=TranscriptStatus.DONE,
    )
    db.add(ep)
    db.flush()
    db.add(Transcript(episode_id=ep.id, words=words if words is not None else _words(text)))
    db.flush()
    return ep


def _segment(db, ep, start_ms=0, end_ms=60_000, **kw):
    kw.setdefault("enrich_status", EnrichmentStatus.DONE)
    seg = Segment(
        episode_id=ep.id,
        start_ms=start_ms,
        end_ms=end_ms,
        duration_ms=end_ms - start_ms,
        title="Clip",
        **kw,
    )
    db.add(seg)
    db.flush()
    return seg


def _run(db, moderator, limit=50):
    return run_batch(lambda: nullcontext(db), moderator, THRESHOLD, limit=limit)


def _reload(db, seg):
    db.expire_all()
    return db.get(Segment, seg.id)


def test_clean_segment_is_auto_approved(db):
    seg = _segment(db, _episode(db))
    moderator = KeywordModerator()
    summary = _run(db, moderator)
    assert summary.approved == [seg.id] and not summary.flagged
    seg = _reload(db, seg)
    assert seg.moderation_status is ModerationStatus.DONE and seg.moderation_attempts == 1
    assert seg.review_status is ReviewStatus.APPROVED and seg.pool is SegmentPool.TEST
    assert seg.review_flags == [] and seg.reviewed_by is None and seg.reviewed_at is not None
    assert seg.review_notes == AUTO_APPROVED_NOTE
    assert set(seg.moderation) == set(CATEGORIES)
    # The whole segment transcript and the title are checked.
    assert moderator.calls == [("Clip", "Bees make honey in the hive all summer long.")]


def test_policy_violation_goes_to_review(db):
    seg = _segment(db, _episode(db, "Some people say vaccines cause autism and that is that."))
    assert _run(db, KeywordModerator()).flagged == [seg.id]
    seg = _reload(db, seg)
    assert seg.review_status is ReviewStatus.PENDING and seg.reviewed_at is None
    assert seg.review_flags == ["moderation:misinformation"]
    assert seg.moderation["misinformation"] == {"score": 0.9, "evidence": "vaccines cause autism"}


@pytest.mark.parametrize(
    ("kwargs", "seg_kwargs", "flags"),
    [
        ({"top_show": True}, {}, ["top_show"]),
        ({}, {"needs_visuals": True}, ["needs_visuals"]),
        ({}, {"enrich_status": EnrichmentStatus.FAILED}, ["enrichment_failed"]),
    ],
)
def test_other_reasons_for_review(db, kwargs, seg_kwargs, flags):
    seg = _segment(db, _episode(db, **kwargs), **seg_kwargs)
    assert _run(db, KeywordModerator()).flagged == [seg.id]
    seg = _reload(db, seg)
    assert seg.review_status is ReviewStatus.PENDING and seg.review_flags == flags
    assert seg.moderation is not None  # still checked, so the reviewer sees the scores


def test_all_reasons_are_kept(db):
    ep = _episode(db, "how to build a pipe bomb and subhuman vermin", top_show=True)
    seg = _segment(db, ep, needs_visuals=True)
    _run(db, KeywordModerator())
    assert _reload(db, seg).review_flags == [
        "moderation:dangerous",
        "moderation:hate",
        "top_show",
        "needs_visuals",
    ]


def test_refusal_goes_to_review(db):
    seg = _segment(db, _episode(db))
    _run(db, KeywordModerator(refuse=True))
    seg = _reload(db, seg)
    assert seg.review_flags == ["moderation_refused"] and seg.moderation == {"refused": True}
    assert seg.review_status is ReviewStatus.PENDING


def test_no_transcript_in_range_goes_to_review_without_a_call(db):
    seg = _segment(db, _episode(db), start_ms=600_000, end_ms=700_000)
    moderator = KeywordModerator()
    assert _run(db, moderator).flagged == [seg.id]
    assert moderator.calls == []
    seg = _reload(db, seg)
    assert seg.review_flags == ["no_transcript"] and seg.moderation is None


def test_only_finished_unreviewed_licensed_segments_are_claimed(db):
    ep = _episode(db)
    todo = _segment(db, ep, 0, 10_000)
    _segment(db, ep, 10_000, 20_000, enrich_status=EnrichmentStatus.PENDING)
    _segment(db, ep, 20_000, 30_000, enrich_status=EnrichmentStatus.PROCESSING)
    _segment(db, ep, 30_000, 40_000, review_status=ReviewStatus.REJECTED)
    _segment(db, ep, 40_000, 50_000, review_status=ReviewStatus.APPROVED)
    _segment(db, ep, 50_000, 60_000, moderation_status=ModerationStatus.DONE)
    _segment(db, _episode(db, rights=False))
    assert _run(db, KeywordModerator()).approved == [todo.id]


def test_retryable_errors_then_fail_to_review(db):
    seg = _segment(db, _episode(db))
    moderator = KeywordModerator(error=ModerationError("overloaded", retryable=True))
    for attempt in range(1, MODERATION.max_attempts + 1):
        summary = _run(db, moderator)
        assert _reload(db, seg).moderation_attempts == attempt
    assert summary.failed == [seg.id]
    seg = _reload(db, seg)
    assert seg.moderation_status is ModerationStatus.FAILED
    assert seg.moderation_error == "overloaded"
    assert seg.review_flags == ["moderation_failed"]
    assert seg.review_status is ReviewStatus.PENDING


def test_permanent_and_unexpected_errors_fail_at_once(db):
    a = _segment(db, _episode(db, top_show=True))
    _run(db, KeywordModerator(error=ModerationError("bad request", retryable=False)))
    assert _reload(db, a).review_flags == ["moderation_failed", "top_show"]
    b = _segment(db, _episode(db))
    assert _run(db, KeywordModerator(error=RuntimeError("bug"))).failed == [b.id]
    assert "RuntimeError" in _reload(db, b).moderation_error


def test_a_human_decision_during_the_check_is_kept(db):
    seg = _segment(db, _episode(db))

    def reviewer_rejects():
        db.execute(
            update(Segment).where(Segment.id == seg.id).values(review_status=ReviewStatus.REJECTED)
        )

    _run(db, KeywordModerator(on_call=reviewer_rejects))
    seg = _reload(db, seg)
    assert seg.review_status is ReviewStatus.REJECTED and seg.review_notes is None


def test_fifty_segments_with_synthetic_violations(db):
    """The task's acceptance check: 50 segments, some violating; flagging routes them."""
    clean_text = "The river delta floods every spring and farmers plant after the water drops."
    expected = {}
    phrases = list(TRIGGERS)
    for i in range(50):
        top = i % 10 == 9  # 5 top-show segments
        violating = i % 5 == 0  # 10 violating segments
        text = clean_text + (f" {phrases[i // 5 % len(phrases)]} today." if violating else "")
        seg = _segment(db, _episode(db, text, top_show=top))
        flags = []
        if violating:
            flags.append(f"moderation:{TRIGGERS[phrases[i // 5 % len(phrases)]]}")
        if top:
            flags.append("top_show")
        expected[seg.id] = flags

    summary = _run(db, KeywordModerator())
    assert len(summary.approved) == 35 and len(summary.flagged) == 15  # 10 violating + 5 top
    db.expire_all()
    for seg_id, flags in expected.items():
        seg = db.get(Segment, seg_id)
        assert seg.review_flags == flags
        assert seg.review_status is (ReviewStatus.PENDING if flags else ReviewStatus.APPROVED)
    flagged_categories = {f.split(":")[1] for flags in expected.values() for f in flags if ":" in f}
    assert flagged_categories == set(TRIGGERS.values())
