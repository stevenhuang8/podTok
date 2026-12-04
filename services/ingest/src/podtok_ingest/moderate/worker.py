"""Stage 5 of ingestion: safety checks, then auto-approve or send to human review.

Claims segments whose enrichment has finished (done or failed) and that nobody has
reviewed yet. Each one gets a policy check over its full transcript (one Claude call),
then is routed:

- no reasons for review -> review_status = approved, pool = test, approved automatically;
- otherwise -> stays pending with `review_flags` saying why; it appears in the admin
  review queue (GET /admin/review-queue).

Reasons for review: a policy category at or above the threshold ("moderation:hate"), a
model refusal ("moderation_refused"), a top show ("top_show": every segment of a top show
is checked by a person), needs-visuals ("needs_visuals"), failed enrichment
("enrichment_failed"), no transcript in the segment's range ("no_transcript"), or a check
that failed for good ("moderation_failed").
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, update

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
from podtok_ingest.enrich import text as textfeat
from podtok_ingest.jobqueue import Stage
from podtok_ingest.moderate.classifier import ModerationError, ModerationResult, Moderator
from podtok_ingest.transcribe.worker import SessionFactory

log = logging.getLogger(__name__)

MODERATION = Stage(
    model=Segment,
    status=Segment.moderation_status,
    attempts=Segment.moderation_attempts,
    error=Segment.moderation_error,
    started_at=Segment.moderation_started_at,
    statuses=ModerationStatus,
    max_attempts=3,
    stale_after=timedelta(hours=1),
)

AUTO_APPROVED_NOTE = "auto-approved: passed the safety checks"


@dataclass(frozen=True)
class Claim:
    segment_id: uuid.UUID
    attempt: int
    episode_id: uuid.UUID
    start_ms: int
    end_ms: int
    title: str | None
    needs_visuals: bool
    enrich_status: EnrichmentStatus


@dataclass
class ModerationSummary:
    approved: list[uuid.UUID] = field(default_factory=list)
    flagged: list[uuid.UUID] = field(default_factory=list)  # sent to human review
    retrying: list[uuid.UUID] = field(default_factory=list)
    failed: list[uuid.UUID] = field(default_factory=list)  # also sent to human review


def claim_batch(session, limit: int) -> list[Claim]:
    rows = MODERATION.claim(
        session,
        limit,
        where=[
            Segment.review_status == ReviewStatus.PENDING,
            Segment.enrich_status.in_([EnrichmentStatus.DONE, EnrichmentStatus.FAILED]),
            Show.rights_allows_segmentation.is_(True),
        ],
        joins=[(Episode, Episode.id == Segment.episode_id), (Show, Show.id == Episode.show_id)],
        order_by=[Segment.created_at, Segment.episode_id, Segment.start_ms],
        returning=[
            Segment.episode_id,
            Segment.start_ms,
            Segment.end_ms,
            Segment.title,
            Segment.needs_visuals,
            Segment.enrich_status,
        ],
    )
    return [Claim(*row) for row in rows]


def review_flags(
    claim: Claim, *, top_show: bool, result: ModerationResult | None, threshold: float
) -> list[str]:
    """Why a person should look at this segment; empty means it can be approved."""
    flags: list[str] = []
    if result is not None:
        if result.refused:
            flags.append("moderation_refused")
        flags += [f"moderation:{c}" for c in result.flagged(threshold)]
    if top_show:
        flags.append("top_show")
    if claim.needs_visuals:
        flags.append("needs_visuals")
    if claim.enrich_status is EnrichmentStatus.FAILED:
        flags.append("enrichment_failed")
    return flags


def _store(session, claim: Claim, flags: list[str], moderation: dict[str, Any] | None) -> None:
    MODERATION.done(session, claim.segment_id, moderation=moderation, review_flags=flags)
    if not flags:
        # Only if still pending: a reviewer may have decided while the check ran.
        session.execute(
            update(Segment)
            .where(Segment.id == claim.segment_id, Segment.review_status == ReviewStatus.PENDING)
            .values(
                review_status=ReviewStatus.APPROVED,
                pool=SegmentPool.TEST,
                reviewed_by=None,
                reviewed_at=func.now(),
                review_notes=AUTO_APPROVED_NOTE,
            )
        )


def run_batch(
    sessions: SessionFactory, moderator: Moderator, threshold: float, limit: int = 50
) -> ModerationSummary:
    with sessions() as session:
        exhausted = MODERATION.fail_exhausted(session)
        claims = claim_batch(session, limit)
    if exhausted:
        log.warning("%d segments failed after their moderation worker stopped", exhausted)
    summary = ModerationSummary()

    episodes: dict[uuid.UUID, tuple[bool, Sequence[dict[str, Any]] | None]] = {}
    for claim in claims:
        if claim.episode_id not in episodes:
            with sessions() as session:
                row = session.execute(
                    select(Show.top_show, Transcript.words)
                    .select_from(Episode)
                    .join(Show, Show.id == Episode.show_id)
                    .outerjoin(Transcript, Transcript.episode_id == Episode.id)
                    .where(Episode.id == claim.episode_id)
                ).one()
            episodes[claim.episode_id] = (row.top_show, row.words)
        top_show, words = episodes[claim.episode_id]
        inside = textfeat.excerpt(words or [], claim.start_ms, claim.end_ms)

        if not inside:
            flags = [
                "no_transcript",
                *review_flags(claim, top_show=top_show, result=None, threshold=threshold),
            ]
            with sessions() as session:
                _store(session, claim, flags, None)
            summary.flagged.append(claim.segment_id)
            log.info("segment %s: no transcript to check; sent to review", claim.segment_id)
            continue

        try:
            result = moderator.moderate(claim.title, textfeat.join(inside))
        except Exception as exc:
            retryable = isinstance(exc, ModerationError) and exc.retryable
            if not isinstance(exc, ModerationError):  # a bug: don't retry blindly
                log.exception("moderating segment %s failed unexpectedly", claim.segment_id)
            message = str(exc) if isinstance(exc, ModerationError) else repr(exc)
            with sessions() as session:
                status = MODERATION.failure(
                    session, claim.segment_id, claim.attempt, message, retryable=retryable
                )
                if status is ModerationStatus.FAILED:
                    flags = review_flags(claim, top_show=top_show, result=None, threshold=threshold)
                    session.execute(
                        update(Segment)
                        .where(Segment.id == claim.segment_id)
                        .values(review_flags=["moderation_failed", *flags])
                    )
            target = summary.retrying if status is ModerationStatus.PENDING else summary.failed
            target.append(claim.segment_id)
            log.warning("segment %s: %s (%s)", claim.segment_id, message, status.value)
            continue

        flags = review_flags(claim, top_show=top_show, result=result, threshold=threshold)
        moderation = {"refused": True} if result.refused else result.scores
        with sessions() as session:
            _store(session, claim, flags, moderation)
        (summary.flagged if flags else summary.approved).append(claim.segment_id)
        log.info(
            "segment %s: %s",
            claim.segment_id,
            f"sent to review ({', '.join(flags)})" if flags else "approved",
        )
    return summary
