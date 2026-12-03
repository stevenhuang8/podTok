import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from podtok_analytics.metrics import (
    Drive,
    Event,
    M,
    drive_metrics,
    plays,
    week4_cohort_day,
    week4_retention,
)

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
FIVE_MIN_MS = 300_000


def ev(type, seg=None, at=0, played=None, **kw) -> Event:
    return Event(
        type=type, ts=T0 + timedelta(seconds=at), segment_id=seg, seconds_played=played, **kw
    )


def drive(*events, minutes=30, ended=True) -> Drive:
    return Drive(uuid.uuid4(), T0, T0 + timedelta(minutes=minutes) if ended else None, list(events))


@pytest.fixture
def segs():
    ids = [uuid.uuid4() for _ in range(4)]
    return ids, dict.fromkeys(ids, FIVE_MIN_MS)


# --- folding events into plays -------------------------------------------------------


def test_play_completed_by_event_or_by_90_percent(segs):
    (a, b, c, _), durations = segs
    d = drive(
        ev("shown", a, 0),
        ev("complete", a, 300),  # no seconds_played: counts the full duration
        ev("shown", b, 301),
        ev("play", b, 600, played=271.0),  # 271 >= 0.9 * 300
        ev("shown", c, 601),
        ev("play", c, 800, played=269.0),  # just under 90%
    )
    pa, pb, pc = plays(d, durations)
    assert (pa.completed, pb.completed, pc.completed) == (True, True, False)
    assert pa.listened_seconds == 300.0
    assert pb.listened_seconds == 271.0


def test_play_order_follows_first_event(segs):
    (a, b, *_), durations = segs
    d = drive(ev("play", b, 50), ev("shown", a, 10), ev("shown", b, 5))
    assert [p.segment_id for p in plays(d, durations)] == [b, a]


def test_session_level_events_are_not_plays(segs):
    _, durations = segs
    assert plays(drive(ev("drive_start"), ev("voice_command")), durations) == []


def test_unknown_duration_never_completes_by_seconds():
    seg = uuid.uuid4()
    (p,) = plays(drive(ev("play", seg, played=9999.0)), {})
    assert not p.completed
    assert p.listened_seconds == 9999.0


# --- drive metrics, hand-computed ----------------------------------------------------


def test_metrics_for_two_hand_computed_drives(segs):
    (a, b, c, d_), durations = segs
    # Drive 1: a skipped at 10s (early), b completed, c not-for-me after completing.
    drive1 = drive(
        ev("shown", a, 0),
        ev("skip", a, 10, played=10.0),
        ev("shown", b, 11),
        ev("complete", b, 311, played=300.0),
        ev("shown", c, 312),
        ev("play", c, 600, played=290.0),
        ev("not_for_me", c, 601, played=290.0),
        ev("voice_command", at=602, metadata={"success": True}),
        ev("voice_command", at=603, metadata={"success": False}),
        ev("play", c, 604, vehicle_moving=True, metadata={"input": "touch"}),
        minutes=60,
    )
    # Drive 2: d skipped at 20s (not early, but unsatisfied), then d... only one segment,
    # and a completed by 90% rule.
    drive2 = drive(
        ev("shown", d_, 0),
        ev("skip", d_, 20, played=20.0),
        ev("shown", a, 21),
        ev("play", a, 300, played=280.0),
        ev("play", a, 301, vehicle_moving=False, metadata={"input": "touch"}),  # parked
        minutes=30,
    )
    m = drive_metrics([drive1, drive2], durations)

    # Satisfied: drive1 -> b (300s) = 5.0 min; drive2 -> a (280s) = 4.667 min. Mean 4.833.
    assert m[M.SATISFIED_MINUTES_PER_DRIVE].value == pytest.approx((300 + 280) / 60 / 2)
    assert m[M.SATISFIED_MINUTES_PER_DRIVE].sample_size == 2
    # 5 plays (a, b, c | d, a); early skips: drive1 a only.
    assert m[M.EARLY_SKIP_RATE].value == pytest.approx(1 / 5)
    assert m[M.EARLY_SKIP_RATE].sample_size == 5
    # Completed: b, c (290 >= 270), a in drive 2 -> 3 / 5.
    assert m[M.COMPLETION_RATE].value == pytest.approx(3 / 5)
    # Segments before the first completion: drive1 -> 1 (a), drive2 -> 1 (d).
    assert m[M.SEGMENTS_TO_FIRST_COMPLETION].value == 1.0
    assert m[M.SEGMENTS_TO_FIRST_COMPLETION].sample_size == 2
    # One touch while moving over 1.5 drive hours.
    assert m[M.SCREEN_TOUCHES_PER_DRIVE_HOUR].value == pytest.approx(1 / 1.5)
    assert m[M.VOICE_COMMAND_SUCCESS_RATE].value == 0.5
    assert m[M.VOICE_COMMAND_SUCCESS_RATE].sample_size == 2
    assert m[M.DRIVES].value == 2


def test_duplicate_events_do_not_double_count(segs):
    (a, *_), durations = segs
    once = drive(ev("shown", a, 0), ev("skip", a, 5, played=5.0))
    twice = drive(*once.events, *once.events)
    assert drive_metrics([once], durations) == drive_metrics([twice], durations)


def test_edge_cases_empty_all_skips_and_no_completion(segs):
    (a, b, *_), durations = segs
    empty = drive_metrics([], durations)
    assert empty[M.SATISFIED_MINUTES_PER_DRIVE].value is None
    assert empty[M.COMPLETION_RATE].value is None
    assert empty[M.DRIVES].value == 0

    all_skips = drive(
        ev("shown", a, 0),
        ev("skip", a, 3, played=3.0),
        ev("shown", b, 4),
        ev("skip", b, 6, played=2.0),
    )
    no_events = drive()
    m = drive_metrics([all_skips, no_events], durations)
    assert m[M.SATISFIED_MINUTES_PER_DRIVE].value == 0.0  # both drives count, 0 minutes
    assert m[M.EARLY_SKIP_RATE].value == 1.0
    assert m[M.COMPLETION_RATE].value == 0.0
    assert m[M.SEGMENTS_TO_FIRST_COMPLETION].value is None
    assert m[M.VOICE_COMMAND_SUCCESS_RATE].value is None


def test_unended_and_bogus_drives_add_no_hours(segs):
    _, durations = segs
    touch = ev("play", uuid.uuid4(), vehicle_moving=True, metadata={"input": "touch"})
    m = drive_metrics([drive(touch, ended=False)], durations)
    assert m[M.SCREEN_TOUCHES_PER_DRIVE_HOUR].value is None
    long = drive(touch, minutes=60 * 48)  # capped at 12 h
    assert drive_metrics([long], durations)[M.SCREEN_TOUCHES_PER_DRIVE_HOUR].value == 1 / 12


# --- retention -----------------------------------------------------------------------


def test_week4_cohort_day():
    assert week4_cohort_day(date(2026, 12, 29)) == date(2026, 12, 1)


def test_week4_retention_window():
    signup = T0
    users = {name: uuid.uuid4() for name in ("day21", "day27", "day28", "day20", "never")}
    starts = [
        (users["day21"], signup + timedelta(days=21)),
        (users["day27"], signup + timedelta(days=27, hours=23)),
        (users["day28"], signup + timedelta(days=28)),  # week 5
        (users["day20"], signup + timedelta(days=20, hours=23)),  # week 3
    ]
    result = week4_retention(dict.fromkeys(users.values(), signup), starts)
    assert result.value == pytest.approx(2 / 5)
    assert result.sample_size == 5
    assert week4_retention({}, []).value is None
