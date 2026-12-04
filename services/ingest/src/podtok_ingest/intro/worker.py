"""Stage 6 of ingestion: a spoken intro for every approved segment.

For each approved segment without an intro: write the script, synthesize it, trim the
silence, encode Ogg Opus, upload, and store intro_text, intro_audio_url and
intro_duration_ms.

- **Length limit:** an intro longer than INTRO_MAX_MS (7 s) is written again with a
  shorter topic (normal -> strict -> minimal). If even the minimal "[Show], N minutes."
  is too long, the segment fails.
- **Cache:** audio is stored by content, at `intros/<sha256(engine, voice, text)>.opus`.
  Identical scripts share one file and aren't synthesized again; the object's metadata
  records its duration.
- **Model failures:** if Claude refuses or the request is rejected, the minimal script is
  used instead of failing the segment.
"""

import hashlib
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select

from podtok_core.db import Episode, IntroStatus, ReviewStatus, Segment, Show
from podtok_ingest.intro.script import LEVELS, ScriptError, SegmentInfo, TopicWriter, write_script
from podtok_ingest.intro.tts import (
    Synthesizer,
    TTSError,
    encode_opus,
    trim_silence,
)
from podtok_ingest.jobqueue import Stage
from podtok_ingest.storage import ObjectStore, StorageError
from podtok_ingest.transcribe.worker import SessionFactory

log = logging.getLogger(__name__)

INTROS = Stage(
    model=Segment,
    status=Segment.intro_status,
    attempts=Segment.intro_attempts,
    error=Segment.intro_error,
    started_at=Segment.intro_started_at,
    statuses=IntroStatus,
    max_attempts=3,
    stale_after=timedelta(minutes=30),
)

CONTENT_TYPE = "audio/ogg; codecs=opus"
MIN_SPEECH_MS = 500  # anything shorter is a broken synthesis


class IntroError(Exception):
    def __init__(self, message: str, *, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class Claim:
    segment_id: uuid.UUID
    attempt: int
    episode_id: uuid.UUID
    title: str | None
    topics: list[str]
    entities: list[dict]
    duration_ms: int


@dataclass(frozen=True)
class Intro:
    text: str
    audio_url: str
    duration_ms: int
    level: str
    cached: bool


@dataclass
class IntroSummary:
    done: list[uuid.UUID] = field(default_factory=list)
    retrying: list[uuid.UUID] = field(default_factory=list)
    failed: list[uuid.UUID] = field(default_factory=list)
    seconds: list[float] = field(default_factory=list)  # wall time per finished intro


def claim_batch(session, limit: int) -> list[Claim]:
    rows = INTROS.claim(
        session,
        limit,
        where=[Segment.review_status == ReviewStatus.APPROVED, Segment.intro_audio_url.is_(None)],
        order_by=[Segment.reviewed_at, Segment.created_at],
        returning=[
            Segment.episode_id,
            Segment.title,
            Segment.topics,
            Segment.entities,
            Segment.duration_ms,
        ],
    )
    return [Claim(*row) for row in rows]


def audio_key(synth: Synthesizer, text: str) -> str:
    digest = hashlib.sha256(f"{synth.name}\n{text}".encode()).hexdigest()
    return f"intros/{digest[:40]}.opus"


def speak(text: str, synth: Synthesizer, store: ObjectStore) -> tuple[str, int, bool]:
    """(object key, duration ms, came from the cache). Uploads only new audio."""
    key = audio_key(synth, text)
    meta = store.head(key)
    if meta and meta.get("duration-ms", "").isdigit():
        return key, int(meta["duration-ms"]), True
    speech = trim_silence(synth.synthesize(text))
    if speech.duration_ms < MIN_SPEECH_MS:
        raise TTSError(f"synthesized audio is only {speech.duration_ms} ms", retryable=True)
    data = encode_opus(speech)
    store.put(
        key,
        data,
        CONTENT_TYPE,
        {"duration-ms": str(speech.duration_ms), "text": text.encode("ascii", "replace").decode()},
    )
    return key, speech.duration_ms, False


def make_intro(
    info: SegmentInfo,
    writer: TopicWriter,
    synth: Synthesizer,
    store: ObjectStore,
    max_ms: int,
) -> Intro:
    lengths = []
    for level in LEVELS:
        try:
            text = write_script(writer, info, level)
        except ScriptError as exc:
            if exc.retryable:
                raise IntroError(str(exc), retryable=True) from exc
            log.warning("topic writer failed (%s); using the minimal intro", exc)
            level, text = "minimal", write_script(writer, info, "minimal")
        try:
            key, duration, cached = speak(text, synth, store)
        except TTSError as exc:
            raise IntroError(str(exc), retryable=exc.retryable) from exc
        except StorageError as exc:
            raise IntroError(str(exc), retryable=exc.retryable) from exc
        if duration <= max_ms:
            return Intro(text, store.url(key), duration, level, cached)
        lengths.append(f"{text!r} {duration} ms")
        if level == "minimal":
            break
    raise IntroError(
        f"every intro was longer than {max_ms} ms: {'; '.join(lengths)}", retryable=False
    )


def run_batch(
    sessions: SessionFactory,
    writer: TopicWriter,
    synth: Synthesizer,
    store: ObjectStore,
    *,
    max_ms: int = 7_000,
    limit: int = 20,
) -> IntroSummary:
    with sessions() as session:
        exhausted = INTROS.fail_exhausted(session)
        claims = claim_batch(session, limit)
        show_titles = dict(
            session.execute(
                select(Episode.id, Show.title)
                .join(Show, Show.id == Episode.show_id)
                .where(Episode.id.in_({c.episode_id for c in claims}))
            ).all()
            if claims
            else []
        )
    if exhausted:
        log.warning("%d intros failed after their worker stopped", exhausted)
    summary = IntroSummary()
    for c in claims:
        info = SegmentInfo(
            show_title=show_titles[c.episode_id],
            title=c.title,
            topics=c.topics,
            entities=c.entities,
            duration_ms=c.duration_ms,
        )
        started = time.monotonic()
        try:
            intro = make_intro(info, writer, synth, store, max_ms)
        except Exception as exc:
            retryable = isinstance(exc, IntroError) and exc.retryable
            if not isinstance(exc, IntroError):  # a bug: don't retry blindly
                log.exception("intro for segment %s failed unexpectedly", c.segment_id)
            message = str(exc) if isinstance(exc, IntroError) else repr(exc)
            with sessions() as session:
                status = INTROS.failure(
                    session, c.segment_id, c.attempt, message, retryable=retryable
                )
            (summary.retrying if status is IntroStatus.PENDING else summary.failed).append(
                c.segment_id
            )
            log.warning("segment %s: %s (%s)", c.segment_id, message, status.value)
            continue
        with sessions() as session:
            INTROS.done(
                session,
                c.segment_id,
                intro_text=intro.text,
                intro_audio_url=intro.audio_url,
                intro_duration_ms=intro.duration_ms,
            )
        elapsed = time.monotonic() - started
        summary.done.append(c.segment_id)
        summary.seconds.append(elapsed)
        log.info(
            "segment %s: %r, %.1f s%s (%s level, %.1f s)",
            c.segment_id,
            intro.text,
            intro.duration_ms / 1000,
            ", cached" if intro.cached else "",
            intro.level,
            elapsed,
        )
    return summary
