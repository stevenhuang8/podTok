"""Stage 4 of ingestion: enrich new segments.

Claims segments with review_status = pending and enrich_status = pending, grouped by
episode so each episode's audio is downloaded once per batch. For each segment: transcript
features (pace, explicit, embedding), audio features (loudness, quality), and one Claude
call (topics, entities, needs-visuals, cut quality).
"""

import logging
import tempfile
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from podtok_core.db import (
    EnrichmentStatus,
    Episode,
    ReviewStatus,
    Segment,
    Show,
    Topic,
    Transcript,
)
from podtok_ingest.embeddings import Embedder
from podtok_ingest.enrich import text as textfeat
from podtok_ingest.enrich.analysis import (
    CUT_WORDS,
    EXCERPT_WORDS,
    AnalysisError,
    Analyzer,
    SegmentText,
)
from podtok_ingest.enrich.audio import AudioAnalysisError, analyze_segment_audio
from podtok_ingest.jobqueue import Stage
from podtok_ingest.transcribe.base import TranscriptionError
from podtok_ingest.transcribe.worker import SessionFactory, download_audio

log = logging.getLogger(__name__)

ENRICHMENT = Stage(
    model=Segment,
    status=Segment.enrich_status,
    attempts=Segment.enrich_attempts,
    error=Segment.enrich_error,
    started_at=Segment.enrich_started_at,
    statuses=EnrichmentStatus,
    max_attempts=3,
    stale_after=timedelta(hours=1),
)


@dataclass(frozen=True)
class Claim:
    segment_id: uuid.UUID
    attempt: int
    episode_id: uuid.UUID
    start_ms: int
    end_ms: int
    title: str | None


@dataclass
class EnrichSummary:
    done: list[uuid.UUID] = field(default_factory=list)
    retrying: list[uuid.UUID] = field(default_factory=list)
    failed: list[uuid.UUID] = field(default_factory=list)


class EnrichError(Exception):
    def __init__(self, message: str, *, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


def claim_batch(session, limit: int) -> list[Claim]:
    rows = ENRICHMENT.claim(
        session,
        limit,
        where=[
            Segment.review_status == ReviewStatus.PENDING,
            Show.rights_allows_segmentation.is_(True),
        ],
        joins=[(Episode, Episode.id == Segment.episode_id), (Show, Show.id == Episode.show_id)],
        order_by=[Segment.created_at, Segment.episode_id, Segment.start_ms],
        returning=[Segment.episode_id, Segment.start_ms, Segment.end_ms, Segment.title],
    )
    return [Claim(*row) for row in rows]


def segment_text(words: Sequence[dict[str, Any]], claim: Claim) -> tuple[list, SegmentText]:
    inside = textfeat.excerpt(words, claim.start_ms, claim.end_ms)
    before = [w for w in words if w["end_ms"] <= claim.start_ms][-CUT_WORDS:]
    after = [w for w in words if w["start_ms"] >= claim.end_ms][:CUT_WORDS]
    mid = max(0, len(inside) // 2 - EXCERPT_WORDS // 2)
    return inside, SegmentText(
        title=claim.title,
        before=textfeat.join(before),
        start=textfeat.join(inside[:EXCERPT_WORDS]),
        middle=textfeat.join(inside[mid : mid + EXCERPT_WORDS])
        if len(inside) > 2 * EXCERPT_WORDS
        else "",
        end=textfeat.join(inside[-EXCERPT_WORDS:]) if len(inside) > EXCERPT_WORDS else "",
        after=textfeat.join(after),
    )


def enrich_segment(
    claim: Claim,
    words: Sequence[dict[str, Any]],
    audio_path: Path,
    embedder: Embedder,
    analyzer: Analyzer,
    topics: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    """All enrichment fields for one segment, as column values."""
    inside, seg_text = segment_text(words, claim)
    if not inside:
        raise EnrichError("no transcript words in the segment's range", retryable=False)
    duration = claim.end_ms - claim.start_ms
    try:
        audio = analyze_segment_audio(audio_path, claim.start_ms, claim.end_ms)
    except AudioAnalysisError as exc:
        raise EnrichError(str(exc), retryable=False) from exc
    try:
        analysis = analyzer.analyze(seg_text, topics)
    except AnalysisError as exc:
        raise EnrichError(str(exc), retryable=exc.retryable) from exc
    return {
        "topics": analysis.topics,
        "entities": analysis.entities,
        "embedding": textfeat.segment_embedding(inside, embedder),
        "explicit": bool(textfeat.explicit_terms(textfeat.join(inside))),
        "needs_visuals": analysis.needs_visuals,
        "quality_score": audio.quality_score,
        "loudness_lufs": audio.loudness_lufs,
        "pace_wpm": textfeat.pace_wpm(inside, duration),
        "cut_quality_score": analysis.cut_quality_score,
    }


def run_batch(
    sessions: SessionFactory,
    embedder: Embedder,
    analyzer: Analyzer,
    client: httpx.Client,
    limit: int = 50,
) -> EnrichSummary:
    with sessions() as session:
        exhausted = ENRICHMENT.fail_exhausted(session)
        claims = claim_batch(session, limit)
        topics = [(t.slug, t.name) for t in session.scalars(select(Topic).order_by(Topic.id))]
    if exhausted:
        log.warning("%d segments failed after their enrichment worker stopped", exhausted)
    summary = EnrichSummary()
    by_episode: dict[uuid.UUID, list[Claim]] = defaultdict(list)
    for c in claims:
        by_episode[c.episode_id].append(c)

    def fail(claim: Claim, message: str, retryable: bool) -> None:
        with sessions() as session:
            status = ENRICHMENT.failure(
                session, claim.segment_id, claim.attempt, message, retryable=retryable
            )
        target = summary.retrying if status is EnrichmentStatus.PENDING else summary.failed
        target.append(claim.segment_id)
        log.warning("segment %s: %s (%s)", claim.segment_id, message, status.value)

    for episode_id, episode_claims in by_episode.items():
        with sessions() as session:
            row = session.execute(
                select(Episode.audio_url, Transcript.words)
                .join(Transcript, Transcript.episode_id == Episode.id)
                .where(Episode.id == episode_id)
            ).first()
        if row is None:
            for c in episode_claims:
                fail(c, "episode transcript is missing", retryable=False)
            continue
        audio_url, words = row
        with tempfile.TemporaryDirectory(prefix="podtok-enrich-") as tmp:
            try:
                audio_path = download_audio(client, audio_url, Path(tmp))
            except TranscriptionError as exc:
                for c in episode_claims:
                    fail(c, str(exc), exc.retryable)
                continue
            for c in episode_claims:
                try:
                    values = enrich_segment(c, words, audio_path, embedder, analyzer, topics)
                except EnrichError as exc:
                    fail(c, str(exc), exc.retryable)
                    continue
                except Exception as exc:  # a bug: don't retry blindly
                    log.exception("enriching segment %s failed unexpectedly", c.segment_id)
                    fail(c, repr(exc), retryable=False)
                    continue
                with sessions() as session:
                    ENRICHMENT.done(session, c.segment_id, **values)
                summary.done.append(c.segment_id)
                log.info(
                    "segment %s: topics %s, %d entities, %s LUFS, quality %.2f, cut %.2f",
                    c.segment_id,
                    values["topics"],
                    len(values["entities"]),
                    values["loudness_lufs"],
                    values["quality_score"],
                    values["cut_quality_score"],
                )
    return summary
