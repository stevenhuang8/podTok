import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from podtok_analytics.cli import build_parser, main
from podtok_analytics.job import compute_day, run
from podtok_analytics.metrics import M
from podtok_core.db import (
    DailyMetric,
    DriveSession,
    Episode,
    EventType,
    PlaybackEvent,
    Segment,
    Show,
    User,
)

DAY = date(2026, 11, 30)
T0 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)


def _user(db, created_at=None) -> User:
    user = User(auth_provider="email", auth_id=f"{uuid.uuid4()}@example.com")
    if created_at:
        user.created_at = created_at
    db.add(user)
    db.flush()
    return user


def _segment(db) -> Segment:
    show = Show(rss_url=f"https://example.com/{uuid.uuid4()}.xml", title="S")
    episode = Episode(show=show, guid=str(uuid.uuid4()), title="E", audio_url="u")
    segment = Segment(episode=episode, start_ms=0, end_ms=300_000, duration_ms=300_000)
    db.add_all([show, episode, segment])
    db.flush()
    return segment


def _session(db, user, started_at, minutes=30) -> DriveSession:
    s = DriveSession(
        user_id=user.id, started_at=started_at, ended_at=started_at + timedelta(minutes=minutes)
    )
    db.add(s)
    db.flush()
    return s


def _event(db, session, segment, type, at, played=None):
    db.add(
        PlaybackEvent(
            id=uuid.uuid4(),
            session_id=session.id,
            user_id=session.user_id,
            segment_id=segment.id if segment else None,
            type=EventType(type),
            seconds_played=played,
            ts=session.started_at + timedelta(seconds=at),
        )
    )


@pytest.fixture
def day_of_drives(db):
    user = _user(db)
    a, b = _segment(db), _segment(db)
    s1 = _session(db, user, T0)
    _event(db, s1, a, "shown", 0)
    _event(db, s1, a, "skip", 5, played=5.0)
    _event(db, s1, b, "shown", 6)
    _event(db, s1, b, "complete", 306, played=300.0)
    # Started just before midnight: its events after midnight still count for DAY.
    s2 = _session(db, user, datetime(2026, 11, 30, 23, 50, tzinfo=UTC))
    _event(db, s2, a, "shown", 0)
    _event(db, s2, a, "play", 1200, played=290.0)
    # Next day's drive must not be included.
    s3 = _session(db, user, datetime(2026, 12, 1, 0, 10, tzinfo=UTC))
    _event(db, s3, a, "shown", 0)
    _event(db, s3, a, "skip", 1, played=1.0)
    db.flush()


def test_compute_day_from_database(db, day_of_drives):
    m = compute_day(db, DAY)
    assert m[M.DRIVES].value == 2
    assert m[M.EARLY_SKIP_RATE].value == pytest.approx(1 / 3)
    assert m[M.COMPLETION_RATE].value == pytest.approx(2 / 3)
    assert m[M.SATISFIED_MINUTES_PER_DRIVE].value == pytest.approx((300 + 290) / 60 / 2)


def test_run_upserts_daily_metrics(db, day_of_drives):
    run(db, [DAY])
    run(db, [DAY])  # re-running replaces, not duplicates
    rows = db.scalars(select(DailyMetric).where(DailyMetric.day == DAY)).all()
    assert len(rows) == 8
    by_name = {r.metric: r for r in rows}
    assert by_name[M.COMPLETION_RATE].value == pytest.approx(2 / 3)
    assert by_name[M.COMPLETION_RATE].sample_size == 3
    assert by_name[M.VOICE_COMMAND_SUCCESS_RATE].value is None


def test_empty_day(db):
    m = compute_day(db, date(2001, 1, 1))
    assert m[M.DRIVES].value == 0
    assert m[M.WEEK4_RETENTION].sample_size == 0


def test_week4_retention_from_database(db):
    day = date(2027, 3, 29)
    signup = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)  # day - 28
    retained, churned, other_cohort = _user(db, signup), _user(db, signup), _user(db)
    _session(db, retained, signup + timedelta(days=24))
    _session(db, churned, signup + timedelta(days=3))
    _session(db, other_cohort, signup + timedelta(days=24))
    m = compute_day(db, day)
    assert m[M.WEEK4_RETENTION].value == 0.5
    assert m[M.WEEK4_RETENTION].sample_size == 2


def test_cli_parses_and_prints_help(capsys):
    assert main([]) == 0
    assert "podtok-analytics" in capsys.readouterr().out
    args = build_parser().parse_args(["compute", "--date", "2026-11-30", "--days", "3"])
    assert args.date == DAY and args.days == 3
