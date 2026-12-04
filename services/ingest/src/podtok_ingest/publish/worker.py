"""Stage 7 of ingestion: publish the audio of every approved segment.

Claims approved segments without audio, grouped by episode so each episode is downloaded
once per batch. For each segment: cut, normalize to -16 LUFS, encode Opus (see
transcode.py), upload to `segments/{segment_id}.opus`, and store `audio_url` and
`audio_loudness_lufs`.

A segment's time range never changes (re-segmenting an episode creates new segment ids),
so the object key is stable and can be served with a long, immutable cache lifetime.
"""

import logging
import tempfile
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import httpx
from sqlalchemy import select

from podtok_core.db import AudioStatus, Episode, ReviewStatus, Segment
from podtok_ingest.jobqueue import Stage
from podtok_ingest.publish.transcode import TranscodeError, TranscodeResult, transcode_segment
from podtok_ingest.storage import ObjectStore, StorageError
from podtok_ingest.transcribe.base import TranscriptionError
from podtok_ingest.transcribe.worker import SessionFactory, download_audio

log = logging.getLogger(__name__)

PUBLISH = Stage(
    model=Segment,
    status=Segment.audio_status,
    attempts=Segment.audio_attempts,
    error=Segment.audio_error,
    started_at=Segment.audio_started_at,
    statuses=AudioStatus,
    max_attempts=3,
    stale_after=timedelta(hours=1),
)

CONTENT_TYPE = "audio/ogg; codecs=opus"


@dataclass(frozen=True)
class Claim:
    segment_id: uuid.UUID
    attempt: int
    episode_id: uuid.UUID
    start_ms: int
    end_ms: int


@dataclass
class PublishSummary:
    done: list[uuid.UUID] = field(default_factory=list)
    retrying: list[uuid.UUID] = field(default_factory=list)
    failed: list[uuid.UUID] = field(default_factory=list)
    off_target: list[uuid.UUID] = field(default_factory=list)  # published, loudness off by > 1 LU
    audio_seconds: float = 0.0  # segment audio published
    work_seconds: float = 0.0  # time spent transcoding and uploading it

    @property
    def realtime_factor(self) -> float | None:
        return self.work_seconds / self.audio_seconds if self.audio_seconds else None


def object_key(segment_id: uuid.UUID) -> str:
    return f"segments/{segment_id}.opus"


def claim_batch(session, limit: int) -> list[Claim]:
    rows = PUBLISH.claim(
        session,
        limit,
        where=[Segment.review_status == ReviewStatus.APPROVED, Segment.audio_url.is_(None)],
        order_by=[Segment.reviewed_at, Segment.episode_id, Segment.start_ms],
        returning=[Segment.episode_id, Segment.start_ms, Segment.end_ms],
    )
    return [Claim(*row) for row in rows]


def publish_segment(
    claim: Claim, source: Path, store: ObjectStore, bitrate: int, workdir: Path
) -> tuple[str, TranscodeResult]:
    out = workdir / f"{claim.segment_id}.opus"
    result = transcode_segment(source, claim.start_ms, claim.end_ms, out, bitrate=bitrate)
    key = object_key(claim.segment_id)
    store.put(
        key,
        out.read_bytes(),
        CONTENT_TYPE,
        {
            "duration-ms": str(result.output.duration_ms),
            "loudness-lufs": str(result.output.integrated_lufs),
        },
    )
    out.unlink()
    return store.url(key), result


def run_batch(
    sessions: SessionFactory,
    client: httpx.Client,
    store: ObjectStore,
    *,
    bitrate: int = 48_000,
    limit: int = 20,
) -> PublishSummary:
    with sessions() as session:
        exhausted = PUBLISH.fail_exhausted(session)
        claims = claim_batch(session, limit)
        urls = dict(
            session.execute(
                select(Episode.id, Episode.audio_url).where(
                    Episode.id.in_({c.episode_id for c in claims})
                )
            ).all()
            if claims
            else []
        )
    if exhausted:
        log.warning("%d segments failed after their audio worker stopped", exhausted)
    summary = PublishSummary()
    by_episode: dict[uuid.UUID, list[Claim]] = defaultdict(list)
    for c in claims:
        by_episode[c.episode_id].append(c)

    def fail(claim: Claim, message: str, retryable: bool) -> None:
        with sessions() as session:
            status = PUBLISH.failure(
                session, claim.segment_id, claim.attempt, message, retryable=retryable
            )
        (summary.retrying if status is AudioStatus.PENDING else summary.failed).append(
            claim.segment_id
        )
        log.warning("segment %s: %s (%s)", claim.segment_id, message, status.value)

    for episode_id, episode_claims in by_episode.items():
        with tempfile.TemporaryDirectory(prefix="podtok-publish-") as tmp:
            workdir = Path(tmp)
            try:
                source = download_audio(client, urls[episode_id], workdir)
            except TranscriptionError as exc:
                for c in episode_claims:
                    fail(c, str(exc), exc.retryable)
                continue
            for c in episode_claims:
                started = time.monotonic()
                try:
                    url, result = publish_segment(c, source, store, bitrate, workdir)
                except (TranscodeError, StorageError) as exc:
                    fail(c, str(exc), exc.retryable)
                    continue
                except Exception as exc:  # a bug: don't retry blindly
                    log.exception("publishing segment %s failed unexpectedly", c.segment_id)
                    fail(c, repr(exc), retryable=False)
                    continue
                with sessions() as session:
                    PUBLISH.done(
                        session,
                        c.segment_id,
                        audio_url=url,
                        audio_loudness_lufs=result.output.integrated_lufs,
                    )
                elapsed = time.monotonic() - started
                summary.done.append(c.segment_id)
                if not result.on_target:
                    summary.off_target.append(c.segment_id)
                    log.warning(
                        "segment %s: published at %.1f LUFS; peaks limit how loud it can go",
                        c.segment_id,
                        result.output.integrated_lufs,
                    )
                summary.audio_seconds += result.output.duration_ms / 1000
                summary.work_seconds += elapsed
                log.info(
                    "segment %s: %.1f -> %.1f LUFS (gain %+.1f dB, limiter %.1f dBFS, "
                    "%d pass%s), peak %s dBTP, %d KB, %.1f s",
                    c.segment_id,
                    result.source.integrated_lufs,
                    result.output.integrated_lufs,
                    result.gain_db,
                    result.limiter_dbfs,
                    result.passes,
                    "" if result.passes == 1 else "es",
                    result.output.true_peak_dbtp,
                    result.bytes // 1024,
                    elapsed,
                )
    return summary
