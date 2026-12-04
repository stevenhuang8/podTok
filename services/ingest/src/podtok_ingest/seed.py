"""Seed catalog backfill (task 11): load a curated show list and drive it through the pipeline.

The show list is a TOML manifest (see `infra/seed/shows.example.toml`). Every show must
say how its segmentation rights were confirmed; nothing is loaded if any entry is invalid.

    podtok-ingest seed load shows.toml        # add/update the shows and their topics
    podtok-ingest seed run --manifest shows.toml   # poll RSS, cap episodes, run every stage
    podtok-ingest seed status --manifest shows.toml [--by-show] [--failures]
    podtok-ingest seed retry transcribe       # failed rows back to pending, attempts reset

The stages themselves are the ordinary workers (tasks 3-9). This module adds the per-show
episode cap, a progress report, a retry for failed rows, and a loop that runs one batch
of each stage per pass until nothing is left to do.
"""

import logging
import time
import tomllib
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, func, literal_column, select, update
from sqlalchemy.orm import InstrumentedAttribute, Session

from podtok_core.db import (
    Episode,
    ModerationStatus,
    ReviewStatus,
    Segment,
    SegmentPool,
    Show,
    ShowTopic,
    Topic,
    TranscriptStatus,
)

log = logging.getLogger(__name__)

# Targets from the task: 500 episodes from 50 shows, 3000+ servable segments, ~10 top shows.
TARGET_SHOWS = 50
TARGET_EPISODES = 500
TARGET_SERVABLE = 3000
TARGET_TOP_SHOWS = 10
TARGET_TOPICS = 20
DEFAULT_EPISODES_PER_SHOW = 10
# Shorter episodes are trailers and bonus clips; segments are 3-15 minutes long.
DEFAULT_MIN_EPISODE_MINUTES = 10


# --- Manifest ------------------------------------------------------------------------------


class ManifestError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class ManifestShow:
    rss_url: str
    rights: str  # how segmentation rights were confirmed
    topics: tuple[str, ...]
    title: str | None = None
    top_show: bool = False
    explicit: bool = False


_SHOW_KEYS = {"rss_url", "rights", "topics", "title", "top_show", "explicit"}


def parse_manifest(text: str) -> list[ManifestShow]:
    """Parse and check a manifest. Raises ManifestError listing every problem found."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError([f"not valid TOML: {exc}"]) from exc
    entries = data.get("shows")
    if not isinstance(entries, list) or not entries:
        raise ManifestError(["no [[shows]] entries"])

    problems: list[str] = []
    shows: list[ManifestShow] = []
    seen: set[str] = set()
    for n, entry in enumerate(entries, start=1):
        where = f"show {n}"
        if not isinstance(entry, dict):
            problems.append(f"{where}: not a table")
            continue
        url = str(entry.get("rss_url", "")).strip()
        if url:
            where = f"show {n} ({url})"
        errors: list[str] = []
        if unknown := set(entry) - _SHOW_KEYS:
            errors.append(f"unknown keys {sorted(unknown)}")
        if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc:
            errors.append("rss_url must be an http(s) URL")
        elif url in seen:
            errors.append("listed twice")
        rights = entry.get("rights")
        if not isinstance(rights, str) or not rights.strip():
            errors.append("rights is required: say how segmentation rights were confirmed")
        topics = entry.get("topics")
        if (
            not isinstance(topics, list)
            or not topics
            or not all(isinstance(t, str) and t.strip() for t in topics)
        ):
            errors.append("topics must be a non-empty list of topic slugs")
            topics = []
        for key in ("top_show", "explicit"):
            if key in entry and not isinstance(entry[key], bool):
                errors.append(f"{key} must be true or false")
        title = entry.get("title")
        if title is not None and not isinstance(title, str):
            errors.append("title must be a string")
        if errors:
            problems.extend(f"{where}: {e}" for e in errors)
            continue
        seen.add(url)
        shows.append(
            ManifestShow(
                rss_url=url,
                rights=rights.strip(),
                topics=tuple(dict.fromkeys(t.strip() for t in topics)),
                title=title.strip() if title else None,
                top_show=entry.get("top_show", False),
                explicit=entry.get("explicit", False),
            )
        )
    if problems:
        raise ManifestError(problems)
    return shows


def read_manifest(path: Path) -> list[ManifestShow]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError([f"can't read {path}: {exc}"]) from exc
    return parse_manifest(text)


def manifest_warnings(shows: Sequence[ManifestShow]) -> list[str]:
    """Departures from the task's targets. Not errors: a smaller first run is fine."""
    warnings = []
    if len(shows) != TARGET_SHOWS:
        warnings.append(f"{len(shows)} shows (target {TARGET_SHOWS})")
    tops = sum(s.top_show for s in shows)
    if tops != TARGET_TOP_SHOWS:
        warnings.append(
            f"{tops} top shows (target {TARGET_TOP_SHOWS}); every segment of a top show "
            "goes to human review"
        )
    topics = {t for s in shows for t in s.topics}
    if len(topics) < TARGET_TOPICS:
        warnings.append(f"covers {len(topics)} topics (target ~{TARGET_TOPICS})")
    return warnings


@dataclass
class LoadResult:
    added: int = 0
    updated: int = 0
    show_ids: list[uuid.UUID] = field(default_factory=list)


def load_shows(session: Session, shows: Sequence[ManifestShow]) -> LoadResult:
    """Add or update every manifest show, rights-cleared, with exactly its manifest topics.

    Unknown topic slugs raise ManifestError before anything is written.
    """
    topic_ids = dict(session.execute(select(Topic.slug, Topic.id)).all())
    unknown = sorted({t for s in shows for t in s.topics} - set(topic_ids))
    if unknown:
        raise ManifestError(
            [f"unknown topic slugs: {', '.join(unknown)} (known: {', '.join(sorted(topic_ids))})"]
        )
    result = LoadResult()
    existing = {
        s.rss_url: s
        for s in session.scalars(select(Show).where(Show.rss_url.in_([m.rss_url for m in shows])))
    }
    for entry in shows:
        show = existing.get(entry.rss_url)
        if show is None:
            show = Show(rss_url=entry.rss_url, title=entry.title or entry.rss_url)
            session.add(show)
            result.added += 1
        else:
            result.updated += 1
            if entry.title:
                show.title = entry.title
        show.rights_allows_segmentation = True
        show.rights_note = entry.rights
        show.top_show = entry.top_show
        show.explicit = bool(show.explicit) or entry.explicit  # never clear a feed's flag
        session.flush()
        session.execute(delete(ShowTopic).where(ShowTopic.show_id == show.id))
        session.add_all(ShowTopic(show_id=show.id, topic_id=topic_ids[t]) for t in entry.topics)
        result.show_ids.append(show.id)
    session.flush()
    return result


def show_ids_for(session: Session, rss_urls: Iterable[str] | None) -> list[uuid.UUID]:
    """The manifest's shows (that are loaded), or every rights-cleared show if no manifest."""
    query = select(Show.id).where(Show.rights_allows_segmentation.is_(True))
    if rss_urls is not None:
        query = query.where(Show.rss_url.in_(list(rss_urls)))
    return list(session.scalars(query.order_by(Show.created_at, Show.id)))


# --- Episode cap ---------------------------------------------------------------------------


@dataclass
class CapResult:
    queued: int = 0  # skipped -> pending
    skipped: int = 0  # pending -> skipped
    short_of_target: dict[uuid.UUID, int] = field(default_factory=dict)  # show -> episodes


_OLDEST = datetime.min.replace(tzinfo=UTC)


def cap_episodes(
    session: Session,
    show_ids: Sequence[uuid.UUID],
    per_show: int = DEFAULT_EPISODES_PER_SHOW,
    *,
    min_duration_ms: int = DEFAULT_MIN_EPISODE_MINUTES * 60_000,
) -> CapResult:
    """Queue each show's newest `per_show` episodes for transcription and skip the rest.

    Episodes already under way (processing, done, or pending a retry) count toward the
    cap and are never touched. Failed episodes don't count, so the next-newest replaces
    them. Episodes known to be shorter than `min_duration_ms` are not chosen. Untouched
    episodes (pending with no attempts, or skipped) move between pending and skipped.
    """
    result = CapResult()
    rows = session.execute(
        select(
            Episode.id,
            Episode.show_id,
            Episode.transcript_status,
            Episode.transcript_attempts,
            Episode.duration_ms,
            Episode.published_at,
        ).where(Episode.show_id.in_(list(show_ids)))
    ).all()
    by_show: dict[uuid.UUID, list[Any]] = {sid: [] for sid in show_ids}
    for row in rows:
        by_show[row.show_id].append(row)

    to_pending: list[uuid.UUID] = []
    to_skipped: list[uuid.UUID] = []
    for show_id, episodes in by_show.items():
        untouched = [
            e
            for e in episodes
            if e.transcript_attempts == 0
            and e.transcript_status in (TranscriptStatus.PENDING, TranscriptStatus.SKIPPED)
        ]
        untouched_ids = {e.id for e in untouched}
        under_way = sum(
            1
            for e in episodes
            if e.id not in untouched_ids and e.transcript_status is not TranscriptStatus.FAILED
        )
        untouched.sort(key=lambda e: (e.published_at or _OLDEST, str(e.id)), reverse=True)
        eligible = [
            e for e in untouched if e.duration_ms is None or e.duration_ms >= min_duration_ms
        ]
        chosen = {e.id for e in eligible[: max(per_show - under_way, 0)]}
        for e in untouched:
            want = TranscriptStatus.PENDING if e.id in chosen else TranscriptStatus.SKIPPED
            if e.transcript_status is not want:
                (to_pending if want is TranscriptStatus.PENDING else to_skipped).append(e.id)
        total = under_way + len(chosen)
        if total < per_show:
            result.short_of_target[show_id] = total

    moves = ((to_pending, TranscriptStatus.PENDING), (to_skipped, TranscriptStatus.SKIPPED))
    for ids, status in moves:
        if ids:
            session.execute(
                update(Episode).where(Episode.id.in_(ids)).values(transcript_status=status)
            )
    result.queued, result.skipped = len(to_pending), len(to_skipped)
    return result


# --- Status --------------------------------------------------------------------------------


@dataclass(frozen=True)
class StageColumns:
    name: str
    model: type
    status: InstrumentedAttribute
    attempts: InstrumentedAttribute
    error: InstrumentedAttribute
    started_at: InstrumentedAttribute
    statuses: type
    stale_after: timedelta


def _stages() -> dict[str, StageColumns]:
    # Imported here: the workers pull in audio and LLM libraries that `seed` mostly doesn't need.
    from podtok_ingest.enrich.worker import ENRICHMENT
    from podtok_ingest.intro.worker import INTROS
    from podtok_ingest.moderate.worker import MODERATION
    from podtok_ingest.publish.worker import PUBLISH
    from podtok_ingest.segment.worker import SEGMENTATION
    from podtok_ingest.transcribe.worker import STALE_AFTER as TRANSCRIBE_STALE

    stages = {
        "transcribe": StageColumns(
            "transcribe",
            Episode,
            Episode.transcript_status,
            Episode.transcript_attempts,
            Episode.transcript_error,
            Episode.transcript_started_at,
            TranscriptStatus,
            TRANSCRIBE_STALE,
        )
    }
    for name, stage in (
        ("segment", SEGMENTATION),
        ("enrich", ENRICHMENT),
        ("moderate", MODERATION),
        ("intros", INTROS),
        ("publish", PUBLISH),
    ):
        stages[name] = StageColumns(
            name,
            stage.model,
            stage.status,
            stage.attempts,
            stage.error,
            stage.started_at,
            stage.statuses,
            stage.stale_after,
        )
    return stages


STAGE_NAMES = ("transcribe", "segment", "enrich", "moderate", "intros", "publish")


def _scoped(query, model: type, show_ids: Sequence[uuid.UUID]):
    if model is Segment:
        query = query.join(Episode, Episode.id == Segment.episode_id)
    return query.where(Episode.show_id.in_(list(show_ids)))


@dataclass
class StageCounts:
    by_status: dict[str, int] = field(default_factory=dict)
    stuck: int = 0  # processing for longer than the stage's stale_after

    def get(self, status: str) -> int:
        return self.by_status.get(status, 0)


@dataclass
class SeedStatus:
    shows: int = 0
    shows_with_fetch_errors: int = 0
    shows_never_fetched: int = 0
    episodes: int = 0
    segments: int = 0
    stages: dict[str, StageCounts] = field(default_factory=dict)
    review: dict[str, int] = field(default_factory=dict)  # approved / rejected / pending
    awaiting_human: int = 0  # safety checks finished, review still pending
    servable: int = 0  # approved, audio and intro published
    pool: dict[str, int] = field(default_factory=dict)  # of servable segments

    @property
    def episodes_in_pipeline(self) -> int:
        return self.episodes - self.stages["transcribe"].get("skipped")


def _stage_counts(session: Session, stage: StageColumns, show_ids) -> StageCounts:
    counts = StageCounts()
    rows = session.execute(
        _scoped(
            select(
                stage.status,
                func.count(),
                func.count().filter(stage.started_at < func.now() - stage.stale_after),
            ),
            stage.model,
            show_ids,
        ).group_by(stage.status)
    ).all()
    for status, n, stale in rows:
        counts.by_status[status.value] = n
        if status.value == "processing":
            counts.stuck = stale
    return counts


def collect_status(session: Session, show_ids: Sequence[uuid.UUID]) -> SeedStatus:
    status = SeedStatus()
    ids = list(show_ids)
    status.shows, status.shows_with_fetch_errors, status.shows_never_fetched = session.execute(
        select(
            func.count(),
            func.count().filter(Show.consecutive_fetch_failures > 0),
            func.count().filter(Show.last_fetched_at.is_(None)),
        ).where(Show.id.in_(ids))
    ).one()
    status.episodes = session.scalar(
        select(func.count()).select_from(Episode).where(Episode.show_id.in_(ids))
    )
    status.segments = session.scalar(
        _scoped(select(func.count()).select_from(Segment), Segment, ids)
    )
    for name, stage in _stages().items():
        status.stages[name] = _stage_counts(session, stage, ids)
    for review, n in session.execute(
        _scoped(select(Segment.review_status, func.count()), Segment, ids).group_by(
            Segment.review_status
        )
    ):
        status.review[review.value] = n
    status.awaiting_human = session.scalar(
        _scoped(select(func.count()).select_from(Segment), Segment, ids).where(
            Segment.review_status == ReviewStatus.PENDING,
            Segment.moderation_status.in_([ModerationStatus.DONE, ModerationStatus.FAILED]),
        )
    )
    for pool, n in session.execute(
        _scoped(select(Segment.pool, func.count()), Segment, ids)
        .where(*servable_clauses())
        .group_by(Segment.pool)
    ):
        status.pool[pool.value] = n
    status.servable = sum(status.pool.values())
    return status


def servable_clauses():
    """What the feed can play: approved, with both the segment audio and its intro."""
    return (
        Segment.review_status == ReviewStatus.APPROVED,
        Segment.audio_url.is_not(None),
        Segment.intro_audio_url.is_not(None),
    )


@dataclass(frozen=True)
class ShowProgress:
    title: str
    top_show: bool
    fetch_error: str | None
    queued: int  # episodes not skipped
    transcribed: int
    segments: int
    servable: int


def show_progress(session: Session, show_ids: Sequence[uuid.UUID]) -> list[ShowProgress]:
    ids = list(show_ids)
    episodes = dict(
        (row[0], row[1:])
        for row in session.execute(
            select(
                Episode.show_id,
                func.count().filter(Episode.transcript_status != TranscriptStatus.SKIPPED),
                func.count().filter(Episode.transcript_status == TranscriptStatus.DONE),
            )
            .where(Episode.show_id.in_(ids))
            .group_by(Episode.show_id)
        )
    )
    segments = dict(
        (row[0], row[1:])
        for row in session.execute(
            select(
                Episode.show_id,
                func.count(),
                func.count().filter(*servable_clauses()),
            )
            .select_from(Segment)
            .join(Episode, Episode.id == Segment.episode_id)
            .where(Episode.show_id.in_(ids))
            .group_by(Episode.show_id)
        )
    )
    shows = session.execute(
        select(Show.id, Show.title, Show.top_show, Show.last_fetch_error)
        .where(Show.id.in_(ids))
        .order_by(Show.title)
    ).all()
    return [
        ShowProgress(
            title=s.title,
            top_show=s.top_show,
            fetch_error=s.last_fetch_error,
            queued=episodes.get(s.id, (0, 0))[0],
            transcribed=episodes.get(s.id, (0, 0))[1],
            segments=segments.get(s.id, (0, 0))[0],
            servable=segments.get(s.id, (0, 0))[1],
        )
        for s in shows
    ]


@dataclass(frozen=True)
class FailureGroup:
    stage: str
    error: str
    count: int


def failure_groups(
    session: Session, show_ids: Sequence[uuid.UUID], per_stage: int = 5
) -> list[FailureGroup]:
    """The most common error messages of failed rows, per stage."""
    groups = []
    for name, stage in _stages().items():
        # Inline literals, not bind parameters, so GROUP BY matches the selected expression.
        error = func.left(
            func.coalesce(stage.error, literal_column("'(no message)'")), literal_column("160")
        )
        rows = session.execute(
            _scoped(select(error, func.count()), stage.model, show_ids)
            .where(stage.status == stage.statuses.FAILED)
            .group_by(error)
            .order_by(func.count().desc())
            .limit(per_stage)
        ).all()
        groups.extend(FailureGroup(name, error, n) for error, n in rows)
    return groups


def render_status(status: SeedStatus) -> str:
    def pct(n: int, total: int) -> str:
        return f"{n / total:.0%}" if total else "-"

    def stage_line(name: str, order: Sequence[str]) -> str:
        counts = status.stages[name]
        parts = [f"{s} {counts.get(s):,}" for s in order if counts.get(s) or s != "skipped"]
        if counts.stuck:
            parts.append(f"STUCK {counts.stuck:,}")
        return f"  {name:<11}" + "  ".join(parts)

    flow = ("pending", "processing", "done", "failed")
    shows = f"Shows       {status.shows:,} (target {TARGET_SHOWS})"
    if status.shows_with_fetch_errors:
        shows += f", {status.shows_with_fetch_errors} with feed errors"
    if status.shows_never_fetched:
        shows += f", {status.shows_never_fetched} never polled"
    lines = [
        shows,
        f"Episodes    {status.episodes_in_pipeline:,} queued of {TARGET_EPISODES:,} target "
        f"({pct(status.episodes_in_pipeline, TARGET_EPISODES)}); "
        f"{status.stages['transcribe'].get('skipped'):,} back-catalog skipped",
        stage_line("transcribe", flow),
        stage_line("segment", flow),
        f"Segments    {status.segments:,}",
        stage_line("enrich", flow),
        stage_line("moderate", flow),
        f"  {'review':<11}approved {status.review.get('approved', 0):,}  "
        f"rejected {status.review.get('rejected', 0):,}  "
        f"awaiting a human {status.awaiting_human:,}",
        stage_line("intros", flow),
        stage_line("publish", flow),
        f"Servable    {status.servable:,} of {TARGET_SERVABLE:,} target "
        f"({pct(status.servable, TARGET_SERVABLE)}); "
        + "  ".join(f"{p} {status.pool.get(p.value, 0):,}" for p in SegmentPool),
    ]
    return "\n".join(lines)


def render_show_progress(rows: Sequence[ShowProgress]) -> str:
    width = min(max((len(r.title) for r in rows), default=10), 48)
    lines = [f"{'show':<{width}}  top  queued  transcribed  segments  servable  feed"]
    for r in rows:
        title = r.title if len(r.title) <= width else r.title[: width - 1] + "…"
        lines.append(
            f"{title:<{width}}  {'yes' if r.top_show else '':<3}  {r.queued:>6}  "
            f"{r.transcribed:>11}  {r.segments:>8}  {r.servable:>8}  "
            f"{('ERROR ' + r.fetch_error[:60]) if r.fetch_error else 'ok'}"
        )
    return "\n".join(lines)


# --- Retry ---------------------------------------------------------------------------------


def retry_failed(session: Session, show_ids: Sequence[uuid.UUID], stage_name: str) -> int:
    """Failed rows of one stage go back to pending with their attempts reset.

    The error message is kept until the next attempt overwrites it.
    """
    stage = _stages()[stage_name]
    ids = select(stage.model.id).where(stage.status == stage.statuses.FAILED)
    ids = _scoped(ids, stage.model, show_ids)
    result = session.execute(
        update(stage.model)
        .where(stage.model.id.in_(ids.scalar_subquery()))
        .values({stage.status: stage.statuses.PENDING, stage.attempts: 0})
        .execution_options(synchronize_session=False)
    )
    return result.rowcount or 0


# --- Driver --------------------------------------------------------------------------------


@dataclass(frozen=True)
class StepOutcome:
    handled: int  # rows the batch took (finished, retrying or failed)
    succeeded: int


Step = Callable[[], StepOutcome]


def drive(
    steps: Sequence[tuple[str, Step]],
    *,
    idle_sleep: float = 30.0,
    max_passes: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
    after_pass: Callable[[int], None] | None = None,
) -> int:
    """Run one batch of every step per pass, in pipeline order, until a pass does nothing.

    A pass where rows were handled but none succeeded (everything retrying) waits
    `idle_sleep` seconds before the next, so transient failures get a moment to clear.
    Returns the number of passes.
    """
    passes = 0
    while True:
        passes += 1
        handled = succeeded = 0
        for name, step in steps:
            outcome = step()
            handled += outcome.handled
            succeeded += outcome.succeeded
            if outcome.handled:
                log.info(
                    "pass %d %s: %d handled, %d succeeded",
                    passes,
                    name,
                    outcome.handled,
                    outcome.succeeded,
                )
        if after_pass is not None:
            after_pass(passes)
        if handled == 0 or (max_passes is not None and passes >= max_passes):
            return passes
        if succeeded == 0:
            sleep(idle_sleep)
