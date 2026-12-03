"""Stage 3 of ingestion: cut transcribed episodes into segments.

Same queue design as transcription: `episodes.segment_status` moves pending -> processing
-> done (or back to pending for a retry, or failed), claimed with FOR UPDATE SKIP LOCKED,
with the slow work (embeddings, Claude calls) outside any transaction.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import and_, delete, func, insert, or_, select, update
from sqlalchemy.orm import Session

from podtok_core.db import (
    Episode,
    ReviewStatus,
    Segment,
    SegmentationStatus,
    Show,
    Transcript,
    TranscriptStatus,
)
from podtok_ingest.embeddings import Embedder
from podtok_ingest.segment.boundaries import DEFAULT_PARAMS, CutParams
from podtok_ingest.segment.context import ContextChecker, ContextCheckError
from podtok_ingest.segment.pipeline import SegmentationResult, segment_words
from podtok_ingest.transcribe.worker import SessionFactory

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(hours=1)


@dataclass
class SegmentSummary:
    done: list[uuid.UUID] = field(default_factory=list)
    retrying: list[uuid.UUID] = field(default_factory=list)
    failed: list[uuid.UUID] = field(default_factory=list)
    segments: int = 0
    rejected: int = 0


def claim_batch(session: Session, limit: int, episode_id: uuid.UUID | None = None):
    stale = func.now() - STALE_AFTER
    candidates = (
        select(Episode.id)
        .join(Show, Show.id == Episode.show_id)
        .where(
            Show.rights_allows_segmentation.is_(True),
            Episode.transcript_status == TranscriptStatus.DONE,
            Episode.segment_attempts < MAX_ATTEMPTS,
            or_(
                Episode.segment_status == SegmentationStatus.PENDING,
                and_(
                    Episode.segment_status == SegmentationStatus.PROCESSING,
                    Episode.segment_started_at < stale,
                ),
            ),
        )
        .order_by(Episode.published_at.desc().nulls_last(), Episode.id)
        .limit(limit)
        .with_for_update(of=Episode, skip_locked=True)
    )
    if episode_id is not None:
        candidates = candidates.where(Episode.id == episode_id)
    rows = session.execute(
        update(Episode)
        .where(Episode.id.in_(candidates.scalar_subquery()))
        .values(
            segment_status=SegmentationStatus.PROCESSING,
            segment_started_at=func.now(),
            segment_attempts=Episode.segment_attempts + 1,
        )
        .returning(Episode.id, Episode.segment_attempts)
    ).all()
    return [(episode_id, attempt) for episode_id, attempt in rows]


def fail_exhausted(session: Session) -> int:
    result = session.execute(
        update(Episode)
        .where(
            Episode.segment_status == SegmentationStatus.PROCESSING,
            Episode.segment_started_at < func.now() - STALE_AFTER,
            Episode.segment_attempts >= MAX_ATTEMPTS,
        )
        .values(
            segment_status=SegmentationStatus.FAILED,
            segment_error="worker stopped during the last attempt",
        )
    )
    return result.rowcount or 0


def store_segments(session: Session, episode_id: uuid.UUID, result: SegmentationResult) -> None:
    session.execute(delete(Segment).where(Segment.episode_id == episode_id))
    if result.segments:
        session.execute(
            insert(Segment),
            [
                {
                    "episode_id": episode_id,
                    "start_ms": s.start_ms,
                    "end_ms": s.end_ms,
                    "duration_ms": s.duration_ms,
                    "title": s.title,
                    "review_status": ReviewStatus.PENDING,
                }
                for s in result.segments
            ],
        )
    session.execute(
        update(Episode)
        .where(Episode.id == episode_id)
        .values(segment_status=SegmentationStatus.DONE, segment_error=None)
    )


def record_failure(
    session: Session, episode_id: uuid.UUID, attempt: int, message: str, retryable: bool
) -> SegmentationStatus:
    retry = retryable and attempt < MAX_ATTEMPTS
    status = SegmentationStatus.PENDING if retry else SegmentationStatus.FAILED
    session.execute(
        update(Episode)
        .where(Episode.id == episode_id)
        .values(segment_status=status, segment_error=message[:2000])
    )
    return status


def run_batch(
    sessions: SessionFactory,
    embedder: Embedder,
    checker: ContextChecker,
    limit: int = 10,
    params: CutParams = DEFAULT_PARAMS,
    episode_id: uuid.UUID | None = None,
) -> SegmentSummary:
    with sessions() as session:
        exhausted = fail_exhausted(session)
        claims = claim_batch(session, limit, episode_id)
    if exhausted:
        log.warning("%d episodes failed after their segmentation worker stopped", exhausted)
    summary = SegmentSummary()
    for claimed_id, attempt in claims:
        with sessions() as session:
            words = session.scalar(
                select(Transcript.words).where(Transcript.episode_id == claimed_id)
            )
        try:
            if words is None:
                raise ContextCheckError("transcript row is missing", retryable=False)
            result = segment_words(words, embedder, checker, params)
        except ContextCheckError as exc:
            with sessions() as session:
                status = record_failure(session, claimed_id, attempt, str(exc), exc.retryable)
            target = summary.retrying if status is SegmentationStatus.PENDING else summary.failed
            target.append(claimed_id)
            log.warning("episode %s: %s (%s)", claimed_id, exc, status.value)
            continue
        except Exception as exc:  # a bug: don't retry blindly
            with sessions() as session:
                record_failure(session, claimed_id, attempt, repr(exc), retryable=False)
            summary.failed.append(claimed_id)
            log.exception("segmenting episode %s failed unexpectedly", claimed_id)
            continue
        with sessions() as session:
            store_segments(session, claimed_id, result)
        summary.done.append(claimed_id)
        summary.segments += len(result.segments)
        summary.rejected += len(result.rejected)
        log.info(
            "episode %s: %d segments, %d rejected (%d sentences)",
            claimed_id,
            len(result.segments),
            len(result.rejected),
            result.sentences,
        )
        for r in result.rejected:
            log.info("  rejected %s-%s: %s", _clock(r.start_ms), _clock(r.end_ms), r.reason)
    return summary


def _clock(ms: int) -> str:
    s = ms // 1000
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
