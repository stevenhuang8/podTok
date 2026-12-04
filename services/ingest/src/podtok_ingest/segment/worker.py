"""Stage 3 of ingestion: cut transcribed episodes into segments.

Same queue design as transcription: `episodes.segment_status` moves pending -> processing
-> done (or back to pending for a retry, or failed), claimed with FOR UPDATE SKIP LOCKED,
with the slow work (embeddings, Claude calls) outside any transaction.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import delete, insert, select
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
from podtok_ingest.jobqueue import Stage
from podtok_ingest.segment.boundaries import DEFAULT_PARAMS, CutParams
from podtok_ingest.segment.context import ContextChecker, ContextCheckError
from podtok_ingest.segment.pipeline import SegmentationResult, segment_words
from podtok_ingest.transcribe.worker import SessionFactory

log = logging.getLogger(__name__)

SEGMENTATION = Stage(
    model=Episode,
    status=Episode.segment_status,
    attempts=Episode.segment_attempts,
    error=Episode.segment_error,
    started_at=Episode.segment_started_at,
    statuses=SegmentationStatus,
    max_attempts=3,
    stale_after=timedelta(hours=1),
)
MAX_ATTEMPTS = SEGMENTATION.max_attempts


@dataclass
class SegmentSummary:
    done: list[uuid.UUID] = field(default_factory=list)
    retrying: list[uuid.UUID] = field(default_factory=list)
    failed: list[uuid.UUID] = field(default_factory=list)
    segments: int = 0
    rejected: int = 0


def claim_batch(session: Session, limit: int, episode_id: uuid.UUID | None = None):
    where = [
        Show.rights_allows_segmentation.is_(True),
        Episode.transcript_status == TranscriptStatus.DONE,
    ]
    if episode_id is not None:
        where.append(Episode.id == episode_id)
    rows = SEGMENTATION.claim(
        session,
        limit,
        where=where,
        joins=[(Show, Show.id == Episode.show_id)],
        order_by=[Episode.published_at.desc().nulls_last()],
    )
    return [(row[0], row[1]) for row in rows]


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
    SEGMENTATION.done(session, episode_id)


def run_batch(
    sessions: SessionFactory,
    embedder: Embedder,
    checker: ContextChecker,
    limit: int = 10,
    params: CutParams = DEFAULT_PARAMS,
    episode_id: uuid.UUID | None = None,
) -> SegmentSummary:
    with sessions() as session:
        exhausted = SEGMENTATION.fail_exhausted(session)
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
                status = SEGMENTATION.failure(
                    session, claimed_id, attempt, str(exc), retryable=exc.retryable
                )
            target = summary.retrying if status is SegmentationStatus.PENDING else summary.failed
            target.append(claimed_id)
            log.warning("episode %s: %s (%s)", claimed_id, exc, status.value)
            continue
        except Exception as exc:  # a bug: don't retry blindly
            with sessions() as session:
                SEGMENTATION.failure(session, claimed_id, attempt, repr(exc), retryable=False)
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
