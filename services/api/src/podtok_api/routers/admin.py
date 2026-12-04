"""Human review of segments (task 7): the queue, one segment, a decision, and the HTML tool.

The queue holds segments the safety checks sent to review: review_status = pending and the
check finished (done or failed). Segments still moving through the pipeline aren't in it.
Top shows come first, then oldest first.

Approved segments enter pool = test (graduation to main happens later, from metrics).
Rejected segments must never be served; the feed only serves review_status = approved.
"""

import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from podtok_api.deps import AdminUser, DbSession
from podtok_core.db import (
    EnrichmentStatus,
    Episode,
    ModerationStatus,
    ReviewStatus,
    Segment,
    SegmentPool,
    Show,
    Transcript,
)

router = APIRouter(prefix="/admin", tags=["admin"])

EXCERPT_WORDS = 80
REVIEW_PAGE = Path(__file__).resolve().parent.parent / "static" / "review.html"


class SegmentReviewOut(BaseModel):
    id: uuid.UUID
    title: str | None
    show_id: uuid.UUID
    show_title: str
    top_show: bool
    episode_id: uuid.UUID
    episode_title: str
    # The episode's audio; play it from start_ms to end_ms (segment audio comes in task 9).
    audio_url: str
    start_ms: int
    end_ms: int
    duration_ms: int
    excerpt: str
    topics: list[str]
    entities: list[dict[str, Any]]
    explicit: bool
    needs_visuals: bool
    quality_score: float | None
    cut_quality_score: float | None
    loudness_lufs: float | None
    pace_wpm: int | None
    review_flags: list[str]
    moderation: dict[str, Any] | None
    moderation_status: ModerationStatus
    moderation_error: str | None
    enrich_status: EnrichmentStatus
    enrich_error: str | None
    review_status: ReviewStatus
    pool: SegmentPool
    reviewed_by: uuid.UUID | None
    reviewed_at: datetime | None
    review_notes: str | None
    # Approval needs finished enrichment (topics and embedding are what ranking uses).
    can_approve: bool
    created_at: datetime


class SegmentDetailOut(SegmentReviewOut):
    transcript: str


class ReviewQueueOut(BaseModel):
    total: int
    items: list[SegmentReviewOut]


class ReviewDecision(BaseModel):
    decision: Literal["approved", "rejected"]
    notes: str | None = Field(default=None, max_length=2000)


def _segment_words(words: list[dict[str, Any]] | None, seg: Segment) -> list[str]:
    """Words whose midpoint is inside the segment (the same rule as the ingest pipeline)."""
    return [
        w["word"]
        for w in words or []
        if seg.start_ms <= (w["start_ms"] + w["end_ms"]) / 2 < seg.end_ms
    ]


def _flags(seg: Segment) -> list[str]:
    flags = list(seg.review_flags)
    if seg.moderation_status is ModerationStatus.FAILED and "moderation_failed" not in flags:
        flags.insert(0, "moderation_failed")
    return flags


def _out(seg: Segment, episode: Episode, show: Show, words: list[str]) -> dict[str, Any]:
    excerpt = " ".join(words[:EXCERPT_WORDS]) + (" …" if len(words) > EXCERPT_WORDS else "")
    return {
        "id": seg.id,
        "title": seg.title,
        "show_id": show.id,
        "show_title": show.title,
        "top_show": show.top_show,
        "episode_id": episode.id,
        "episode_title": episode.title,
        "audio_url": episode.audio_url,
        "start_ms": seg.start_ms,
        "end_ms": seg.end_ms,
        "duration_ms": seg.duration_ms,
        "excerpt": excerpt,
        "topics": seg.topics,
        "entities": seg.entities,
        "explicit": seg.explicit,
        "needs_visuals": seg.needs_visuals,
        "quality_score": seg.quality_score,
        "cut_quality_score": seg.cut_quality_score,
        "loudness_lufs": seg.loudness_lufs,
        "pace_wpm": seg.pace_wpm,
        "review_flags": _flags(seg),
        "moderation": seg.moderation,
        "moderation_status": seg.moderation_status,
        "moderation_error": seg.moderation_error,
        "enrich_status": seg.enrich_status,
        "enrich_error": seg.enrich_error,
        "review_status": seg.review_status,
        "pool": seg.pool,
        "reviewed_by": seg.reviewed_by,
        "reviewed_at": seg.reviewed_at,
        "review_notes": seg.review_notes,
        "can_approve": seg.enrich_status is EnrichmentStatus.DONE,
        "created_at": seg.created_at,
    }


def _queue_filter():
    return (
        Segment.review_status == ReviewStatus.PENDING,
        Segment.moderation_status.in_([ModerationStatus.DONE, ModerationStatus.FAILED]),
    )


@router.get("/review-queue")
def review_queue(
    db: DbSession,
    admin: AdminUser,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> ReviewQueueOut:
    total = db.scalar(select(func.count()).select_from(Segment).where(*_queue_filter()))
    rows = db.execute(
        select(Segment, Episode, Show)
        .join(Episode, Episode.id == Segment.episode_id)
        .join(Show, Show.id == Episode.show_id)
        .where(*_queue_filter())
        .order_by(Show.top_show.desc(), Segment.created_at, Segment.id)
        .limit(limit)
        .offset(offset)
    ).all()
    episode_ids = {episode.id for _, episode, _ in rows}
    transcripts = dict(
        db.execute(
            select(Transcript.episode_id, Transcript.words).where(
                Transcript.episode_id.in_(episode_ids)
            )
        ).all()
        if episode_ids
        else []
    )
    items = [
        SegmentReviewOut(
            **_out(seg, episode, show, _segment_words(transcripts.get(episode.id), seg))
        )
        for seg, episode, show in rows
    ]
    return ReviewQueueOut(total=total or 0, items=items)


def _detail(db: Session, segment_id: uuid.UUID) -> SegmentDetailOut:
    row = db.execute(
        select(Segment, Episode, Show, Transcript.words)
        .join(Episode, Episode.id == Segment.episode_id)
        .join(Show, Show.id == Episode.show_id)
        .outerjoin(Transcript, Transcript.episode_id == Episode.id)
        .where(Segment.id == segment_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Segment not found")
    seg, episode, show, words = row
    seg_words = _segment_words(words, seg)
    return SegmentDetailOut(**_out(seg, episode, show, seg_words), transcript=" ".join(seg_words))


@router.get("/segments/{segment_id}")
def get_segment(segment_id: uuid.UUID, db: DbSession, admin: AdminUser) -> SegmentDetailOut:
    return _detail(db, segment_id)


@router.post("/segments/{segment_id}/review")
def review_segment(
    segment_id: uuid.UUID, body: ReviewDecision, db: DbSession, admin: AdminUser
) -> SegmentDetailOut:
    """Record a decision. A later decision replaces an earlier one (including automatic)."""
    seg = db.get(Segment, segment_id, with_for_update=True)
    if seg is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Segment not found")
    if body.decision == "approved":
        if seg.enrich_status is not EnrichmentStatus.DONE:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Segment can't be approved until enrichment has finished "
                f"(enrichment is {seg.enrich_status.value})",
            )
        if seg.review_status is not ReviewStatus.APPROVED:
            seg.pool = SegmentPool.TEST
        seg.review_status = ReviewStatus.APPROVED
    else:
        seg.review_status = ReviewStatus.REJECTED
    seg.reviewed_by = admin.id
    seg.reviewed_at = func.now()
    seg.review_notes = (body.notes or "").strip() or None
    db.commit()
    return _detail(db, segment_id)


@router.get("/review", response_class=HTMLResponse, include_in_schema=False)
def review_page() -> HTMLResponse:
    """The review tool. The page itself is public; its data calls need an admin token."""
    return HTMLResponse(
        REVIEW_PAGE.read_text(encoding="utf-8"),
        headers={
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; media-src *; img-src * data:; "
                "frame-ancestors 'none'"
            ),
            "Cache-Control": "no-store",
        },
    )
