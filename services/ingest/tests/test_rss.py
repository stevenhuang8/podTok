import logging
import uuid

import httpx
import pytest
from sqlalchemy import select

from podtok_core.db import Episode, Show, TranscriptStatus
from podtok_ingest.rss import (
    FeedFetchError,
    FeedParseError,
    fetch_feed,
    parse_duration,
    parse_feed,
    poll_all,
)


def rss(*items: str, title: str = "Science Hour", explicit: str = "false") -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>{title}</title>
    <itunes:author>Example Media</itunes:author>
    <description>Explainers about science.</description>
    <itunes:image href="https://example.com/art.jpg"/>
    <itunes:explicit>{explicit}</itunes:explicit>
    {"".join(items)}
  </channel>
</rss>""".encode()


def item(guid: str, title: str = "Episode", duration: str = "00:42:10", audio: bool = True) -> str:
    enclosure = (
        f'<enclosure url="https://cdn.example.com/{guid}.mp3" type="audio/mpeg" length="1"/>'
        if audio
        else ""
    )
    return f"""<item>
      <guid isPermaLink="false">{guid}</guid>
      <title>{title}</title>
      <description>About {title}</description>
      <pubDate>Mon, 23 Nov 2026 10:00:00 GMT</pubDate>
      <itunes:duration>{duration}</itunes:duration>
      {enclosure}
    </item>"""


FEED = rss(item("ep-1", "Black holes"), item("ep-2", "Tides", duration="1530"))


def no_sleep(_seconds: float) -> None:
    pass


def make_client(routes: dict[str, httpx.Response | list[httpx.Response]], seen=None):
    """httpx client serving canned responses by URL; a list is served in order."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        response = routes[str(request.url)]
        if isinstance(response, list):
            response = response.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    return httpx.Client(transport=httpx.MockTransport(handler))


def add_show(db, url: str, *, allowed: bool = True) -> Show:
    show = Show(rss_url=url, title="placeholder", rights_allows_segmentation=allowed)
    db.add(show)
    db.flush()
    return show


def episodes_of(db, show: Show) -> list[Episode]:
    return db.scalars(
        select(Episode).where(Episode.show_id == show.id).order_by(Episode.guid)
    ).all()


# --- parsing --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("01:02:03", 3_723_000),
        ("42:10", 2_530_000),
        ("1530", 1_530_000),
        ("90.5", 90_500),
        ("", None),
        (None, None),
        ("abc", None),
        ("1:2:3:4", None),
    ],
)
def test_parse_duration(value, expected):
    assert parse_duration(value) == expected


def test_parse_feed_extracts_show_and_episodes():
    feed = parse_feed(rss(item("a"), item("no-audio", audio=False), explicit="true"))
    assert feed.title == "Science Hour"
    assert feed.author == "Example Media"
    assert feed.artwork_url == "https://example.com/art.jpg"
    assert feed.explicit is True
    assert [e.guid for e in feed.episodes] == ["a"]  # item without audio enclosure skipped
    ep = feed.episodes[0]
    assert ep.audio_url == "https://cdn.example.com/a.mp3"
    assert ep.duration_ms == 2_530_000
    assert ep.published_at.isoformat() == "2026-11-23T10:00:00+00:00"


@pytest.mark.parametrize(
    ("value", "expected"),
    [("true", True), ("yes", True), ("explicit", True), ("false", False), ("clean", False)],
)
def test_parse_feed_explicit_flag(value, expected):
    assert parse_feed(rss(item("a"), explicit=value)).explicit is expected


def test_parse_feed_rejects_garbage():
    with pytest.raises(FeedParseError):
        parse_feed(b"<html><body>not a feed")


# --- fetching -------------------------------------------------------------------------------


def test_fetch_sends_conditional_headers_and_handles_304():
    seen: list[httpx.Request] = []
    client = make_client({"https://f/rss": httpx.Response(304)}, seen)
    result = fetch_feed(client, "https://f/rss", etag='"abc"', last_modified="Mon, 1 Jan 2026")
    assert result.not_modified
    assert seen[0].headers["If-None-Match"] == '"abc"'
    assert seen[0].headers["If-Modified-Since"] == "Mon, 1 Jan 2026"
    assert seen[0].headers["User-Agent"].startswith("podtok-ingest/")


def test_fetch_retries_transient_errors_with_backoff():
    sleeps: list[float] = []
    client = make_client(
        {
            "https://f/rss": [
                httpx.ConnectError("boom"),
                httpx.Response(503),
                httpx.Response(200, content=FEED, headers={"ETag": '"v2"'}),
            ]
        }
    )
    result = fetch_feed(client, "https://f/rss", sleep=sleeps.append, backoff_seconds=1)
    assert result.etag == '"v2"'
    assert sleeps == [1, 2]


def test_fetch_does_not_retry_404():
    sleeps: list[float] = []
    client = make_client({"https://f/rss": [httpx.Response(404)]})
    with pytest.raises(FeedFetchError) as exc:
        fetch_feed(client, "https://f/rss", sleep=sleeps.append)
    assert not exc.value.retryable
    assert sleeps == []


# --- polling (database) ----------------------------------------------------------------------


def test_poll_only_ingests_rights_cleared_shows_and_survives_bad_feeds(db):
    allowed_a = add_show(db, "https://a/rss")
    allowed_b = add_show(db, "https://b/rss")
    broken_404 = add_show(db, "https://c/rss")
    broken_xml = add_show(db, "https://d/rss")
    blocked = add_show(db, "https://e/rss", allowed=False)
    client = make_client(
        {
            "https://a/rss": httpx.Response(200, content=FEED, headers={"ETag": '"a1"'}),
            "https://b/rss": httpx.Response(200, content=rss(item("ep-1"), title="Other")),
            "https://c/rss": httpx.Response(404),
            "https://d/rss": httpx.Response(200, content=b"<<<not xml"),
        }
    )

    summary = poll_all(db, client, sleep=no_sleep)

    assert summary.added == 3
    assert summary.errors == 2
    assert [e.guid for e in episodes_of(db, allowed_a)] == ["ep-1", "ep-2"]
    # Same guid in another feed is a different episode.
    assert [e.guid for e in episodes_of(db, allowed_b)] == ["ep-1"]
    assert episodes_of(db, blocked) == []
    assert all(e.transcript_status is TranscriptStatus.PENDING for e in episodes_of(db, allowed_a))

    assert allowed_a.title == "Science Hour"
    assert allowed_a.publisher == "Example Media"
    assert allowed_a.feed_etag == '"a1"'
    assert allowed_a.last_fetched_at is not None
    assert broken_404.consecutive_fetch_failures == 1
    assert broken_404.last_fetch_error == "HTTP 404"
    assert broken_xml.consecutive_fetch_failures == 1
    assert blocked.last_fetched_at is None


def test_poll_is_idempotent_and_keeps_transcript_status(db):
    show = add_show(db, "https://a/rss")
    client = make_client({"https://a/rss": [httpx.Response(200, content=FEED)] * 2})
    poll_all(db, client, sleep=no_sleep)
    first = {e.guid: e.id for e in episodes_of(db, show)}
    episodes_of(db, show)[0].transcript_status = TranscriptStatus.DONE
    db.flush()

    summary = poll_all(db, client, sleep=no_sleep)

    assert summary.added == 0
    assert summary.results[0].updated == 2
    db.expire_all()
    eps = episodes_of(db, show)
    assert {e.guid: e.id for e in eps} == first
    assert eps[0].transcript_status is TranscriptStatus.DONE


def test_poll_updates_metadata_on_republish(db):
    show = add_show(db, "https://a/rss")
    client = make_client(
        {
            "https://a/rss": [
                httpx.Response(200, content=rss(item("ep-1", "Old title"))),
                httpx.Response(200, content=rss(item("ep-1", "New title"))),
            ]
        }
    )
    poll_all(db, client, sleep=no_sleep)
    poll_all(db, client, sleep=no_sleep)
    db.expire_all()
    assert [e.title for e in episodes_of(db, show)] == ["New title"]


def test_not_modified_leaves_episodes_and_resets_failures(db):
    show = add_show(db, "https://a/rss")
    show.consecutive_fetch_failures = 2
    client = make_client({"https://a/rss": httpx.Response(304)})
    summary = poll_all(db, client, sleep=no_sleep)
    assert summary.results[0].status == "not_modified"
    assert show.consecutive_fetch_failures == 0


def test_alert_logged_after_three_consecutive_failures(db, caplog):
    add_show(db, f"https://{uuid.uuid4()}/rss")
    show = db.scalars(select(Show)).one()
    client = make_client({show.rss_url: httpx.Response(500)})
    with caplog.at_level(logging.WARNING, logger="podtok_ingest.rss"):
        for _ in range(3):
            poll_all(db, client, sleep=no_sleep)
    assert show.consecutive_fetch_failures == 3
    levels = [r.levelno for r in caplog.records if "feed failed" in r.getMessage()]
    assert levels == [logging.WARNING, logging.WARNING, logging.ERROR]
    assert "ALERT" in caplog.records[-1].getMessage()


# --- back-catalog cap (task 11) -------------------------------------------------------------


def dated_item(guid: str, day: int) -> str:
    return item(guid).replace("Mon, 23 Nov 2026", f"{day:02d} Nov 2026")


def test_first_poll_queues_only_the_newest_episodes(db, monkeypatch):
    from podtok_core.config import Settings

    monkeypatch.setattr("podtok_ingest.rss.get_settings", lambda: Settings(rss_backlog_episodes=2))
    show = add_show(db, "https://a/rss")
    first = rss(*(dated_item(f"ep-{d:02d}", d) for d in (3, 1, 4, 2)))
    second = rss(*(dated_item(f"ep-{d:02d}", d) for d in (3, 1, 4, 2, 5, 6, 7)))
    client = make_client(
        {"https://a/rss": [httpx.Response(200, content=first), httpx.Response(200, content=second)]}
    )

    poll_all(db, client, sleep=no_sleep)
    status = {e.guid: e.transcript_status for e in episodes_of(db, show)}
    assert status == {
        "ep-01": TranscriptStatus.SKIPPED,
        "ep-02": TranscriptStatus.SKIPPED,
        "ep-03": TranscriptStatus.PENDING,
        "ep-04": TranscriptStatus.PENDING,
    }

    # Later polls queue every new episode and leave the skipped ones alone.
    poll_all(db, client, sleep=no_sleep)
    db.expire_all()
    status = {e.guid: e.transcript_status for e in episodes_of(db, show)}
    assert [g for g, s in sorted(status.items()) if s is TranscriptStatus.PENDING] == [
        "ep-03",
        "ep-04",
        "ep-05",
        "ep-06",
        "ep-07",
    ]


def test_failed_first_fetch_doesnt_lift_the_cap(db, monkeypatch):
    from podtok_core.config import Settings

    monkeypatch.setattr("podtok_ingest.rss.get_settings", lambda: Settings(rss_backlog_episodes=1))
    show = add_show(db, "https://a/rss")
    feed = rss(*(dated_item(f"ep-{d}", d) for d in (1, 2, 3)))
    client = make_client(
        {"https://a/rss": [httpx.Response(404), httpx.Response(200, content=feed)]}
    )
    poll_all(db, client, sleep=no_sleep)
    poll_all(db, client, sleep=no_sleep)
    pending = [e.guid for e in episodes_of(db, show) if e.transcript_status.value == "pending"]
    assert pending == ["ep-3"]
