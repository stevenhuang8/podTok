"""Stage 2 of ingestion: transcribe pending episodes.

Postgres is the queue: `episodes.transcript_status` moves pending -> processing -> done, or
back to pending for a retry, or to failed. Workers claim episodes with
`FOR UPDATE SKIP LOCKED`, so several can run at once without taking the same episode, and
the long transcription runs outside any transaction.
"""

import logging
import tempfile
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import httpx
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from podtok_core.db import Episode, Show, Transcript, TranscriptStatus
from podtok_ingest.rss import USER_AGENT
from podtok_ingest.transcribe.base import (
    AudioSource,
    Transcriber,
    TranscriptionError,
    TranscriptResult,
)
from podtok_ingest.transcribe.deepgram import RemoteFetchError

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
# A "processing" episode older than this is assumed to belong to a crashed worker.
STALE_AFTER = timedelta(hours=6)
MAX_AUDIO_BYTES = 1_500_000_000  # ~1.5 GB; podcast MP3s are typically 30-150 MB

SessionFactory = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True)
class Claim:
    episode_id: uuid.UUID
    audio_url: str
    attempt: int


@dataclass
class TranscribeSummary:
    done: list[uuid.UUID] = field(default_factory=list)
    retrying: list[uuid.UUID] = field(default_factory=list)
    failed: list[uuid.UUID] = field(default_factory=list)


def claim_batch(session: Session, limit: int) -> list[Claim]:
    """Mark up to `limit` episodes as processing and return them, newest first.

    Takes pending episodes and ones stuck in processing past STALE_AFTER, only from shows
    whose rights allow segmentation (rights can be revoked after ingest).
    """
    stale = func.now() - STALE_AFTER
    candidates = (
        select(Episode.id)
        .join(Show, Show.id == Episode.show_id)
        .where(
            Show.rights_allows_segmentation.is_(True),
            Episode.transcript_attempts < MAX_ATTEMPTS,
            or_(
                Episode.transcript_status == TranscriptStatus.PENDING,
                and_(
                    Episode.transcript_status == TranscriptStatus.PROCESSING,
                    Episode.transcript_started_at < stale,
                ),
            ),
        )
        .order_by(Episode.published_at.desc().nulls_last(), Episode.id)
        .limit(limit)
        .with_for_update(of=Episode, skip_locked=True)
        # Chosen once: as a plain IN-subquery the planner may re-run it (LIMIT and SKIP
        # LOCKED then pick other rows), claiming more than `limit`.
        .cte("claimable")
        .prefix_with("MATERIALIZED")
    )
    rows = session.execute(
        update(Episode)
        .where(Episode.id.in_(select(candidates.c.id)))
        .values(
            transcript_status=TranscriptStatus.PROCESSING,
            transcript_started_at=func.now(),
            transcript_attempts=Episode.transcript_attempts + 1,
        )
        .returning(Episode.id, Episode.audio_url, Episode.transcript_attempts)
    ).all()
    return [Claim(*row) for row in rows]


def fail_exhausted(session: Session) -> int:
    """Stale processing episodes that have used every attempt become failed."""
    result = session.execute(
        update(Episode)
        .where(
            Episode.transcript_status == TranscriptStatus.PROCESSING,
            Episode.transcript_started_at < func.now() - STALE_AFTER,
            Episode.transcript_attempts >= MAX_ATTEMPTS,
        )
        .values(
            transcript_status=TranscriptStatus.FAILED,
            transcript_error="worker stopped during the last attempt",
        )
    )
    return result.rowcount or 0


def download_audio(client: httpx.Client, url: str, directory: Path) -> Path:
    suffix = PurePosixPath(urlsplit(url).path).suffix[:8] or ".audio"
    path = directory / f"episode{suffix}"
    try:
        with client.stream(
            "GET", url, headers={"User-Agent": USER_AGENT}, follow_redirects=True
        ) as resp:
            if resp.status_code != 200:
                raise TranscriptionError(
                    f"audio download returned {resp.status_code}",
                    retryable=resp.status_code in {408, 429} or resp.status_code >= 500,
                )
            size = 0
            with path.open("wb") as f:
                for chunk in resp.iter_bytes(1 << 20):
                    size += len(chunk)
                    if size > MAX_AUDIO_BYTES:
                        raise TranscriptionError("audio file too large", retryable=False)
                    f.write(chunk)
    except httpx.HTTPError as exc:
        raise TranscriptionError(f"audio download failed: {exc}", retryable=True) from exc
    return path


def transcribe_claim(
    claim: Claim, transcriber: Transcriber, client: httpx.Client
) -> TranscriptResult:
    with tempfile.TemporaryDirectory(prefix="podtok-stt-") as tmp:
        if transcriber.needs_local_file:
            path = download_audio(client, claim.audio_url, Path(tmp))
            return transcriber.transcribe(AudioSource(claim.audio_url, path))
        try:
            return transcriber.transcribe(AudioSource(claim.audio_url))
        except RemoteFetchError as exc:
            log.info("%s; uploading the file instead (%s)", exc, claim.episode_id)
            path = download_audio(client, claim.audio_url, Path(tmp))
            return transcriber.transcribe(AudioSource(claim.audio_url, path))


def store_transcript(session: Session, episode_id: uuid.UUID, result: TranscriptResult) -> None:
    stmt = insert(Transcript).values(
        episode_id=episode_id, words=result.words, language=result.language, engine=result.engine
    )
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["episode_id"],
            set_={
                "words": stmt.excluded.words,
                "language": stmt.excluded.language,
                "engine": stmt.excluded.engine,
            },
        )
    )
    session.execute(
        update(Episode)
        .where(Episode.id == episode_id)
        .values(transcript_status=TranscriptStatus.DONE, transcript_error=None)
    )


def record_failure(session: Session, claim: Claim, error: TranscriptionError) -> TranscriptStatus:
    retry = error.retryable and claim.attempt < MAX_ATTEMPTS
    status = TranscriptStatus.PENDING if retry else TranscriptStatus.FAILED
    session.execute(
        update(Episode)
        .where(Episode.id == claim.episode_id)
        .values(transcript_status=status, transcript_error=str(error)[:2000])
    )
    return status


def run_batch(
    sessions: SessionFactory,
    transcriber: Transcriber,
    client: httpx.Client,
    limit: int = 10,
) -> TranscribeSummary:
    with sessions() as session:
        exhausted = fail_exhausted(session)
        claims = claim_batch(session, limit)
    if exhausted:
        log.warning("%d episodes failed after their worker stopped", exhausted)
    summary = TranscribeSummary()
    for claim in claims:
        log.info(
            "transcribing %s (attempt %d) with %s",
            claim.episode_id,
            claim.attempt,
            transcriber.name,
        )
        try:
            result = transcribe_claim(claim, transcriber, client)
            if not result.words:
                raise TranscriptionError("no speech detected", retryable=False)
        except TranscriptionError as exc:
            with sessions() as session:
                status = record_failure(session, claim, exc)
            target = summary.retrying if status is TranscriptStatus.PENDING else summary.failed
            target.append(claim.episode_id)
            log.warning("episode %s: %s (%s)", claim.episode_id, exc, status.value)
            continue
        except Exception as exc:  # a bug or an unexpected library error: don't retry blindly
            with sessions() as session:
                record_failure(session, claim, TranscriptionError(repr(exc), retryable=False))
            summary.failed.append(claim.episode_id)
            log.exception("episode %s failed unexpectedly", claim.episode_id)
            continue
        with sessions() as session:
            store_transcript(session, claim.episode_id, result)
        summary.done.append(claim.episode_id)
        log.info("episode %s: %d words, %s", claim.episode_id, len(result.words), result.engine)
    return summary
