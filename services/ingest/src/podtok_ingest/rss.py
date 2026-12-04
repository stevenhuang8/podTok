"""Stage 1 of ingestion: poll podcast RSS feeds and upsert episodes.

Only shows with `rights_allows_segmentation = true` are polled. New episodes are stored
with `transcript_status = pending`, which queues them for transcription. On a show's first
poll that stores episodes, only the newest `RSS_BACKLOG_EPISODES` are queued; the rest of the back
catalog is stored as `skipped`.
"""

import logging
import re
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import feedparser
import httpx
from sqlalchemy import exists, literal_column, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from podtok_core import get_settings
from podtok_core.db import Episode, Show, TranscriptStatus

log = logging.getLogger(__name__)

USER_AGENT = "podtok-ingest/0.1 (podcast segment indexer)"
ALERT_AFTER_FAILURES = 3
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class FeedError(Exception):
    """A feed could not be fetched or parsed."""


class FeedFetchError(FeedError):
    def __init__(self, message: str, *, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


class FeedParseError(FeedError):
    pass


@dataclass(frozen=True)
class ParsedEpisode:
    guid: str
    title: str
    audio_url: str
    description: str | None = None
    published_at: datetime | None = None
    duration_ms: int | None = None


@dataclass(frozen=True)
class ParsedFeed:
    title: str | None
    author: str | None
    description: str | None
    artwork_url: str | None
    explicit: bool
    episodes: list[ParsedEpisode]


@dataclass(frozen=True)
class FetchResult:
    not_modified: bool
    content: bytes = b""
    etag: str | None = None
    last_modified: str | None = None


@dataclass
class ShowPollResult:
    show_id: uuid.UUID
    status: str  # "ok" | "not_modified" | "error"
    added: int = 0
    updated: int = 0
    error: str | None = None


@dataclass
class PollSummary:
    results: list[ShowPollResult] = field(default_factory=list)

    @property
    def added(self) -> int:
        return sum(r.added for r in self.results)

    @property
    def errors(self) -> int:
        return sum(r.status == "error" for r in self.results)


# --- Parsing -------------------------------------------------------------------------------


def parse_duration(value: Any) -> int | None:
    """Parse itunes:duration ("HH:MM:SS", "MM:SS" or seconds) into milliseconds."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parts = [float(p) for p in text.split(":")]
    except ValueError:
        return None
    if len(parts) > 3 or any(p < 0 for p in parts):
        return None
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + part
    return int(seconds * 1000)


def _audio_url(entry: Any) -> str | None:
    candidates = list(entry.get("enclosures", [])) + [
        link for link in entry.get("links", []) if link.get("rel") == "enclosure"
    ]
    for enclosure in candidates:
        href = enclosure.get("href") or enclosure.get("url")
        if href and str(enclosure.get("type", "audio/")).startswith("audio/"):
            return href
    return None


def _published_at(entry: Any) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime(*parsed[:6], tzinfo=UTC)


_CHANNEL_EXPLICIT = re.compile(rb"<itunes:explicit>\s*([A-Za-z]+)\s*</itunes:explicit>", re.I)


def _channel_explicit(content: bytes, parsed_value: Any) -> bool:
    """feedparser only understands the legacy "yes"/"clean"; Apple's spec now uses true/false."""
    if parsed_value is not None:
        return bool(parsed_value)
    channel_header = content.split(b"<item", 1)[0]
    match = _CHANNEL_EXPLICIT.search(channel_header)
    return bool(match) and match.group(1).lower() in (b"true", b"yes", b"explicit")


def parse_feed(content: bytes) -> ParsedFeed:
    parsed = feedparser.parse(content)
    feed = parsed.get("feed", {})
    if parsed.get("bozo") and not parsed.get("entries") and not feed.get("title"):
        raise FeedParseError(f"unparseable feed: {parsed.get('bozo_exception')!r}")

    episodes: list[ParsedEpisode] = []
    for entry in parsed.get("entries", []):
        audio_url = _audio_url(entry)
        if not audio_url:
            continue  # not an audio episode (trailer page, video-only item, ...)
        episodes.append(
            ParsedEpisode(
                guid=entry.get("id") or entry.get("guid") or audio_url,
                title=(entry.get("title") or "Untitled").strip(),
                audio_url=audio_url,
                description=entry.get("summary"),
                published_at=_published_at(entry),
                duration_ms=parse_duration(entry.get("itunes_duration")),
            )
        )

    image = feed.get("image") or {}
    return ParsedFeed(
        title=feed.get("title"),
        author=feed.get("author") or feed.get("itunes_author"),
        description=feed.get("subtitle") or feed.get("summary"),
        artwork_url=image.get("href") if isinstance(image, dict) else None,
        explicit=_channel_explicit(content, feed.get("itunes_explicit")),
        episodes=episodes,
    )


# --- Fetching ------------------------------------------------------------------------------


def fetch_feed(
    client: httpx.Client,
    url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    max_attempts: int = 3,
    backoff_seconds: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
) -> FetchResult:
    """GET a feed with conditional headers, retrying transient failures with backoff."""
    headers = {"User-Agent": USER_AGENT}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    for attempt in range(1, max_attempts + 1):
        try:
            response = client.get(url, headers=headers, follow_redirects=True)
            if response.status_code == 304:
                return FetchResult(not_modified=True, etag=etag, last_modified=last_modified)
            if response.status_code in _RETRYABLE_STATUS:
                raise FeedFetchError(f"HTTP {response.status_code}", retryable=True)
            if response.status_code >= 400:
                raise FeedFetchError(f"HTTP {response.status_code}", retryable=False)
            return FetchResult(
                not_modified=False,
                content=response.content,
                etag=response.headers.get("ETag"),
                last_modified=response.headers.get("Last-Modified"),
            )
        except httpx.TransportError as exc:
            error = FeedFetchError(f"{exc.__class__.__name__}: {exc}", retryable=True)
        except FeedFetchError as exc:
            error = exc
        if not error.retryable or attempt == max_attempts:
            raise error
        sleep(backoff_seconds * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


# --- Storage -------------------------------------------------------------------------------


_OLDEST = datetime.min.replace(tzinfo=UTC)


def upsert_episodes(
    session: Session,
    show_id: uuid.UUID,
    episodes: Iterable[ParsedEpisode],
    *,
    backlog_limit: int | None = None,
) -> tuple[int, int]:
    """Insert new episodes and refresh metadata of known ones. Returns (added, updated).

    Republished items keep their transcript status, so they are not re-processed. With
    `backlog_limit`, only the newest that many episodes are inserted as pending; older new
    ones are inserted as skipped.
    """
    episodes = list(episodes)
    keep: set[str] | None = None
    if backlog_limit is not None:
        newest = sorted(episodes, key=lambda e: e.published_at or _OLDEST, reverse=True)
        keep = {e.guid for e in newest[: max(backlog_limit, 0)]}
    rows: dict[str, dict[str, Any]] = {}
    for ep in episodes:
        rows[ep.guid] = {  # last occurrence wins if a feed repeats a guid
            "show_id": show_id,
            "guid": ep.guid,
            "title": ep.title,
            "description": ep.description,
            "published_at": ep.published_at,
            "audio_url": ep.audio_url,
            "duration_ms": ep.duration_ms,
            "transcript_status": (
                TranscriptStatus.PENDING
                if keep is None or ep.guid in keep
                else TranscriptStatus.SKIPPED
            ),
        }
    if not rows:
        return 0, 0

    stmt = insert(Episode).values(list(rows.values()))
    stmt = stmt.on_conflict_do_update(
        constraint="uq_episodes_show_id_guid",
        set_={
            col: stmt.excluded[col]
            for col in ("title", "description", "published_at", "audio_url", "duration_ms")
        },
    ).returning(literal_column("(xmax = 0)").label("inserted"))
    inserted_flags = session.execute(stmt).scalars().all()
    added = sum(1 for flag in inserted_flags if flag)
    return added, len(inserted_flags) - added


def _apply_feed_metadata(show: Show, feed: ParsedFeed) -> None:
    show.title = feed.title or show.title
    show.publisher = feed.author or show.publisher
    show.description = feed.description or show.description
    show.artwork_url = feed.artwork_url or show.artwork_url
    show.explicit = show.explicit or feed.explicit  # never auto-clear an explicit flag


def poll_show(
    session: Session, client: httpx.Client, show: Show, **fetch_kwargs: Any
) -> ShowPollResult:
    """Fetch and store one show's feed. Errors are recorded on the show, not raised."""
    now = datetime.now(UTC)
    try:
        fetched = fetch_feed(
            client,
            show.rss_url,
            etag=show.feed_etag,
            last_modified=show.feed_last_modified,
            **fetch_kwargs,
        )
        if fetched.not_modified:
            result = ShowPollResult(show.id, "not_modified")
        else:
            feed = parse_feed(fetched.content)
            # First episodes for this show: cap the back catalog. (Not last_fetched_at: a
            # failed first fetch sets it too.)
            first_poll = not session.scalar(select(exists().where(Episode.show_id == show.id)))
            backlog = get_settings().rss_backlog_episodes if first_poll else None
            with session.begin_nested():
                added, updated = upsert_episodes(
                    session, show.id, feed.episodes, backlog_limit=backlog
                )
            _apply_feed_metadata(show, feed)
            show.feed_etag = fetched.etag
            show.feed_last_modified = fetched.last_modified
            result = ShowPollResult(show.id, "ok", added=added, updated=updated)
    except FeedError as exc:
        show.consecutive_fetch_failures += 1
        show.last_fetch_error = str(exc)
        show.last_fetched_at = now
        level = (
            logging.ERROR
            if show.consecutive_fetch_failures >= ALERT_AFTER_FAILURES
            else (logging.WARNING)
        )
        log.log(
            level,
            "%sfeed failed for show %s (%s), %d consecutive failures: %s",
            "ALERT: " if level == logging.ERROR else "",
            show.id,
            show.rss_url,
            show.consecutive_fetch_failures,
            exc,
        )
        return ShowPollResult(show.id, "error", error=str(exc))

    show.consecutive_fetch_failures = 0
    show.last_fetch_error = None
    show.last_fetched_at = now
    return result


def poll_all(session: Session, client: httpx.Client, **fetch_kwargs: Any) -> PollSummary:
    """Poll every rights-cleared show, committing after each so one bad feed can't block others."""
    shows = session.scalars(
        select(Show).where(Show.rights_allows_segmentation.is_(True)).order_by(Show.created_at)
    ).all()
    summary = PollSummary()
    for show in shows:
        result = poll_show(session, client, show, **fetch_kwargs)
        session.commit()
        summary.results.append(result)
        if result.status == "ok":
            log.info("show %s: +%d new, %d updated", show.id, result.added, result.updated)
    log.info(
        "rss poll done: %d shows, %d new episodes, %d errors",
        len(summary.results),
        summary.added,
        summary.errors,
    )
    return summary
