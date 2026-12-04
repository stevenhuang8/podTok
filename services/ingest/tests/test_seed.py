import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from podtok_core.db import (
    AudioStatus,
    EnrichmentStatus,
    Episode,
    IntroStatus,
    ModerationStatus,
    ReviewStatus,
    Segment,
    SegmentationStatus,
    Show,
    ShowTopic,
    Topic,
    TranscriptStatus,
)
from podtok_ingest.cli import main
from podtok_ingest.seed import (
    ManifestError,
    ManifestShow,
    StepOutcome,
    cap_episodes,
    collect_status,
    drive,
    failure_groups,
    load_shows,
    manifest_warnings,
    parse_manifest,
    read_manifest,
    render_show_progress,
    render_status,
    retry_failed,
    show_ids_for,
    show_progress,
)

EXAMPLE = Path(__file__).resolve().parents[3] / "infra" / "seed" / "shows.example.toml"
MIN = 60_000


def entry(url="https://feeds.example.com/a.xml", **kw) -> str:
    fields = {"rss_url": url, "rights": "CC BY 4.0", "topics": ["science"], **kw}

    def toml(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, list):
            return "[" + ", ".join(toml(x) for x in v) + "]"
        return f'"{v}"'

    body = "\n".join(f"{k} = {toml(v)}" for k, v in fields.items() if v is not None)
    return f"[[shows]]\n{body}\n"


# --- manifest -------------------------------------------------------------------------------


def test_example_manifest_parses():
    shows = read_manifest(EXAMPLE)
    assert len(shows) == 2
    assert shows[1].top_show is True
    assert shows[0].topics == ("science", "education")


def test_parse_manifest_reads_every_field():
    [show] = parse_manifest(
        entry(title=" Tides ", topics=["science", "science", "history"], top_show=True)
    )
    assert show == ManifestShow(
        rss_url="https://feeds.example.com/a.xml",
        rights="CC BY 4.0",
        topics=("science", "history"),
        title="Tides",
        top_show=True,
        explicit=False,
    )


def test_parse_manifest_reports_every_problem():
    text = (
        entry("https://a/rss", rights="  ")
        + entry("ftp://b/rss")
        + entry("https://c/rss", topics=[])
        + entry("https://d/rss", top_show="yes", colour="red")
        + entry("https://e/rss")
        + entry("https://e/rss")
    )
    with pytest.raises(ManifestError) as exc:
        parse_manifest(text)
    problems = "\n".join(exc.value.problems)
    assert "show 1 (https://a/rss): rights is required" in problems
    assert "show 2 (ftp://b/rss): rss_url must be an http(s) URL" in problems
    assert "show 3 (https://c/rss): topics must be a non-empty list" in problems
    assert "top_show must be true or false" in problems
    assert "unknown keys ['colour']" in problems
    assert "show 6 (https://e/rss): listed twice" in problems
    assert len(exc.value.problems) == 6


@pytest.mark.parametrize("text", ["", "shows = 3", "not toml ["])
def test_parse_manifest_rejects_empty_or_broken_files(text):
    with pytest.raises(ManifestError):
        parse_manifest(text)


def test_manifest_warnings_compare_with_the_targets():
    shows = parse_manifest(entry(top_show=True))
    warnings = manifest_warnings(shows)
    assert warnings == [
        "1 shows (target 50)",
        "1 top shows (target 10); every segment of a top show goes to human review",
        "covers 1 topics (target ~20)",
    ]


def test_cli_load_refuses_an_invalid_manifest(tmp_path, caplog):
    path = tmp_path / "shows.toml"
    path.write_text(entry(rights=None))
    assert main(["seed", "load", str(path)]) == 2
    assert "nothing loaded" in caplog.text


# --- loading --------------------------------------------------------------------------------


def topic_slugs(db, show) -> set[str]:
    return set(
        db.scalars(
            select(Topic.slug)
            .join(ShowTopic, ShowTopic.topic_id == Topic.id)
            .where(ShowTopic.show_id == show.id)
        )
    )


def test_load_shows_adds_rights_cleared_shows_with_topics(db):
    shows = parse_manifest(
        entry("https://a/rss", title="A", topics=["science", "history"], top_show=True)
        + entry("https://b/rss", explicit=True)
    )
    result = load_shows(db, shows)
    assert (result.added, result.updated) == (2, 0)
    a = db.scalar(select(Show).where(Show.rss_url == "https://a/rss"))
    b = db.scalar(select(Show).where(Show.rss_url == "https://b/rss"))
    assert a.title == "A" and b.title == "https://b/rss"
    assert a.rights_allows_segmentation and a.rights_note == "CC BY 4.0"
    assert a.top_show and not b.top_show
    assert b.explicit and not a.explicit
    assert topic_slugs(db, a) == {"science", "history"}
    assert set(show_ids_for(db, ["https://a/rss", "https://b/rss"])) == set(result.show_ids)


def test_load_shows_updates_existing_shows_in_place(db):
    show = Show(rss_url="https://a/rss", title="Feed title", explicit=True)
    db.add(show)
    db.flush()
    load_shows(db, parse_manifest(entry("https://a/rss", topics=["history"])))
    result = load_shows(db, parse_manifest(entry("https://a/rss", topics=["arts", "comedy"])))
    assert (result.added, result.updated) == (0, 1)
    assert result.show_ids == [show.id]
    assert show.title == "Feed title"  # no manifest title: the feed's stays
    assert show.explicit  # the feed said explicit; the manifest can't clear it
    assert show.rights_allows_segmentation
    assert topic_slugs(db, show) == {"arts", "comedy"}


def test_load_shows_rejects_unknown_topics_before_writing(db):
    shows = parse_manifest(entry("https://a/rss") + entry("https://b/rss", topics=["cooking"]))
    with pytest.raises(ManifestError, match="unknown topic slugs: cooking"):
        load_shows(db, shows)
    assert db.scalar(select(func.count()).select_from(Show)) == 0


# --- episode cap ----------------------------------------------------------------------------


def make_show(db, url=None, **kw) -> Show:
    show = Show(
        rss_url=url or f"https://example.com/{uuid.uuid4()}.xml",
        title=kw.pop("title", "Show"),
        rights_allows_segmentation=True,
        **kw,
    )
    db.add(show)
    db.flush()
    return show


def make_episode(db, show, *, days_ago=0, minutes=45, **kw) -> Episode:
    ep = Episode(
        show_id=show.id,
        guid=kw.pop("guid", str(uuid.uuid4())),
        title="Ep",
        audio_url="https://cdn.example.com/ep.mp3",
        published_at=datetime.now(UTC) - timedelta(days=days_ago),
        duration_ms=None if minutes is None else minutes * MIN,
        **kw,
    )
    db.add(ep)
    db.flush()
    return ep


def statuses(db, episodes) -> list[str]:
    db.expire_all()
    return [db.get(Episode, e.id).transcript_status.value for e in episodes]


def test_cap_queues_the_newest_long_enough_episodes(db):
    show = make_show(db)
    eps = [
        make_episode(db, show, days_ago=0, minutes=4),  # a trailer
        make_episode(db, show, days_ago=1),
        make_episode(db, show, days_ago=2, minutes=None),  # unknown length: eligible
        make_episode(db, show, days_ago=3),
        make_episode(db, show, days_ago=4),
    ]
    result = cap_episodes(db, [show.id], per_show=3, min_duration_ms=10 * MIN)
    assert statuses(db, eps) == ["skipped", "pending", "pending", "pending", "skipped"]
    assert (result.queued, result.skipped) == (0, 2)
    assert result.short_of_target == {}

    # Idempotent; and raising the cap brings skipped episodes back.
    assert cap_episodes(db, [show.id], per_show=3, min_duration_ms=10 * MIN).skipped == 0
    result = cap_episodes(db, [show.id], per_show=5, min_duration_ms=10 * MIN)
    assert statuses(db, eps) == ["skipped", "pending", "pending", "pending", "pending"]
    assert result.queued == 1
    assert result.short_of_target == {show.id: 4}


def test_cap_counts_work_under_way_and_replaces_failures(db):
    show = make_show(db)
    done = make_episode(db, show, days_ago=10, transcript_status=TranscriptStatus.DONE)
    retrying = make_episode(db, show, days_ago=11, transcript_attempts=1)
    failed = make_episode(
        db, show, days_ago=0, transcript_status=TranscriptStatus.FAILED, transcript_attempts=3
    )
    fresh = [make_episode(db, show, days_ago=d) for d in (1, 2, 3)]
    cap_episodes(db, [show.id], per_show=3)
    assert statuses(db, [done, retrying, failed]) == ["done", "pending", "failed"]
    # Two slots are taken by work under way; the failed one doesn't count.
    assert statuses(db, fresh) == ["pending", "skipped", "skipped"]


def test_cap_only_touches_the_given_shows(db):
    seeded, other = make_show(db), make_show(db)
    a = make_episode(db, seeded, days_ago=1)
    b = make_episode(db, other, days_ago=1)
    cap_episodes(db, [seeded.id], per_show=0)
    assert statuses(db, [a, b]) == ["skipped", "pending"]


# --- status, failures, retry -----------------------------------------------------------------


def make_segment(db, episode, start_min=0, **kw) -> Segment:
    seg = Segment(
        episode_id=episode.id,
        start_ms=start_min * MIN,
        end_ms=(start_min + 5) * MIN,
        duration_ms=5 * MIN,
        title="Seg",
        **kw,
    )
    db.add(seg)
    db.flush()
    return seg


SERVABLE = dict(
    enrich_status=EnrichmentStatus.DONE,
    moderation_status=ModerationStatus.DONE,
    review_status=ReviewStatus.APPROVED,
    intro_status=IntroStatus.DONE,
    intro_audio_url="https://s3/intros/x.opus",
    audio_status=AudioStatus.DONE,
    audio_url="https://s3/segments/x.opus",
)


@pytest.fixture
def pipeline(db):
    """Two seeded shows at various stages, plus an unrelated show that must not be counted."""
    a = make_show(db, title="Alpha", top_show=True)
    b = make_show(db, title="Beta", last_fetch_error="HTTP 404", consecutive_fetch_failures=2)
    other = make_show(db, title="Other")
    ep1 = make_episode(
        db, a, transcript_status=TranscriptStatus.DONE, segment_status=SegmentationStatus.DONE
    )
    make_episode(db, a, transcript_status=TranscriptStatus.SKIPPED)
    make_episode(
        db,
        a,
        transcript_status=TranscriptStatus.PROCESSING,
        transcript_started_at=datetime.now(UTC) - timedelta(days=1),
    )
    make_episode(
        db,
        b,
        transcript_status=TranscriptStatus.FAILED,
        transcript_attempts=3,
        transcript_error="audio download returned 404",
    )
    make_episode(
        db,
        b,
        transcript_status=TranscriptStatus.FAILED,
        transcript_attempts=3,
        transcript_error="audio download returned 404",
    )
    make_episode(db, b)
    make_segment(db, ep1, 0, **SERVABLE)
    make_segment(db, ep1, 5, **{**SERVABLE, "audio_url": None, "audio_status": "pending"})
    make_segment(
        db,
        ep1,
        10,
        enrich_status=EnrichmentStatus.DONE,
        moderation_status=ModerationStatus.DONE,
        review_flags=["top_show"],
    )
    make_segment(
        db,
        ep1,
        15,
        enrich_status=EnrichmentStatus.DONE,
        moderation_status=ModerationStatus.DONE,
        review_status=ReviewStatus.REJECTED,
    )
    make_segment(db, ep1, 20)
    other_ep = make_episode(db, other, transcript_status=TranscriptStatus.DONE)
    make_segment(db, other_ep, 0, **SERVABLE)
    return [a.id, b.id]


def test_collect_status_counts_every_stage(db, pipeline):
    status = collect_status(db, pipeline)
    assert (status.shows, status.shows_with_fetch_errors, status.shows_never_fetched) == (2, 1, 2)
    assert status.episodes == 6
    assert status.episodes_in_pipeline == 5
    t = status.stages["transcribe"]
    assert t.by_status == {"done": 1, "skipped": 1, "processing": 1, "failed": 2, "pending": 1}
    assert t.stuck == 1
    assert status.stages["segment"].get("done") == 1
    assert status.segments == 5
    assert status.stages["enrich"].by_status == {"done": 4, "pending": 1}
    assert status.review == {"approved": 2, "pending": 2, "rejected": 1}
    assert status.awaiting_human == 1
    assert status.servable == 1
    assert status.pool == {"test": 1}

    text = render_status(status)
    assert "Shows       2 (target 50), 1 with feed errors, 2 never polled" in text
    assert "Episodes    5 queued of 500 target (1%); 1 back-catalog skipped" in text
    assert "STUCK 1" in text
    assert "awaiting a human 1" in text
    assert "Servable    1 of 3,000 target (0%); test 1  main 0" in text


def test_show_progress_and_failures(db, pipeline):
    rows = show_progress(db, pipeline)
    assert [(r.title, r.queued, r.transcribed, r.segments, r.servable) for r in rows] == [
        ("Alpha", 2, 1, 5, 1),
        ("Beta", 3, 0, 0, 0),
    ]
    table = render_show_progress(rows)
    assert "ERROR HTTP 404" in table
    assert table.splitlines()[1].startswith("Alpha  yes")

    groups = failure_groups(db, pipeline)
    assert [(g.stage, g.error, g.count) for g in groups] == [
        ("transcribe", "audio download returned 404", 2)
    ]


def test_retry_failed_resets_attempts_for_the_seeded_shows_only(db, pipeline):
    other = make_show(db)
    outside = make_episode(
        db, other, transcript_status=TranscriptStatus.FAILED, transcript_attempts=3
    )
    assert retry_failed(db, pipeline, "transcribe") == 2
    assert retry_failed(db, pipeline, "enrich") == 0
    db.expire_all()
    retried = db.scalars(
        select(Episode).where(Episode.show_id == pipeline[1], Episode.transcript_error.is_not(None))
    ).all()
    assert [(e.transcript_status, e.transcript_attempts) for e in retried] == [
        (TranscriptStatus.PENDING, 0)
    ] * 2
    assert db.get(Episode, outside.id).transcript_status is TranscriptStatus.FAILED


def test_retry_failed_works_for_segment_stages(db, pipeline):
    db.execute(
        update(Segment)
        .where(Segment.review_status == ReviewStatus.APPROVED)
        .values(intro_status=IntroStatus.FAILED, intro_attempts=3)
    )
    # One of the two approved seeded segments, plus the unrelated show's one.
    assert retry_failed(db, pipeline, "intros") == 2


# --- driver ---------------------------------------------------------------------------------


class FakeStep:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.outcomes.pop(0) if self.outcomes else StepOutcome(0, 0)


def test_drive_runs_passes_until_nothing_is_left():
    first = FakeStep([StepOutcome(2, 2), StepOutcome(1, 1)])
    second = FakeStep([StepOutcome(0, 0), StepOutcome(3, 3), StepOutcome(1, 0)])
    sleeps, reports = [], []
    passes = drive(
        [("a", first), ("b", second)],
        sleep=sleeps.append,
        idle_sleep=7,
        after_pass=reports.append,
    )
    assert passes == 4
    assert (first.calls, second.calls) == (4, 4)
    assert sleeps == [7]  # pass 3 only retried: wait before pass 4
    assert reports == [1, 2, 3, 4]


def test_drive_stops_at_max_passes():
    busy = FakeStep([StepOutcome(1, 1)] * 10)
    assert drive([("a", busy)], max_passes=3, sleep=lambda _: None) == 3
