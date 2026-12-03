"""v1 success metrics (PRD "Success metrics"), as pure functions over one day's drives.

A day's metrics cover the drive sessions that *started* that UTC day, including their events
after midnight. A "play" is one segment within one session: every event for that segment in
that session is folded into one `Play`, so duplicate or repeated events don't double-count.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import fmean
from typing import Any

COMPLETION_FRACTION = 0.9  # played >= 90% of the segment counts as complete
EARLY_SKIP_S = 15  # early-skip rate threshold
UNSATISFIED_SKIP_S = 30  # a skip this early means the listen wasn't satisfying
MAX_SESSION_HOURS = 12  # cap for sessions with implausible end times
RETENTION_WEEK = 4  # week-4 retention: days 21-27 after sign-up


class M:
    """Metric names, as stored in daily_metrics.metric."""

    SATISFIED_MINUTES_PER_DRIVE = "satisfied_minutes_per_drive"
    EARLY_SKIP_RATE = "early_skip_rate"
    COMPLETION_RATE = "completion_rate"
    SEGMENTS_TO_FIRST_COMPLETION = "segments_to_first_completion"
    WEEK4_RETENTION = "week4_retention"
    SCREEN_TOUCHES_PER_DRIVE_HOUR = "screen_touches_per_drive_hour"
    VOICE_COMMAND_SUCCESS_RATE = "voice_command_success_rate"
    DRIVES = "drives"


@dataclass(frozen=True)
class Event:
    type: str
    ts: datetime
    segment_id: uuid.UUID | None = None
    seconds_played: float | None = None
    vehicle_moving: bool | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Drive:
    id: uuid.UUID
    started_at: datetime
    ended_at: datetime | None
    events: list[Event]


@dataclass(frozen=True)
class MetricValue:
    value: float | None
    sample_size: int


@dataclass
class Play:
    segment_id: uuid.UUID
    first_ts: datetime
    duration_s: float | None
    max_seconds: float = 0.0
    complete_event: bool = False
    early_skip: bool = False
    unsatisfied_skip: bool = False
    not_for_me: bool = False

    @property
    def completed(self) -> bool:
        if self.complete_event:
            return True
        return bool(self.duration_s) and self.max_seconds >= COMPLETION_FRACTION * self.duration_s

    @property
    def satisfied(self) -> bool:
        return self.completed and not self.not_for_me and not self.unsatisfied_skip

    @property
    def listened_seconds(self) -> float:
        seconds = self.max_seconds
        if self.complete_event and self.duration_s:
            seconds = max(seconds, self.duration_s)
        return min(seconds, self.duration_s) if self.duration_s else seconds


def plays(drive: Drive, durations_ms: dict[uuid.UUID, int]) -> list[Play]:
    """Fold a drive's segment events into plays, in the order segments were first seen."""
    by_segment: dict[uuid.UUID, Play] = {}
    for e in sorted(drive.events, key=lambda e: e.ts):
        if e.segment_id is None:
            continue
        play = by_segment.get(e.segment_id)
        if play is None:
            duration_ms = durations_ms.get(e.segment_id)
            play = by_segment[e.segment_id] = Play(
                e.segment_id, e.ts, duration_ms / 1000 if duration_ms else None
            )
        if e.seconds_played is not None:
            play.max_seconds = max(play.max_seconds, e.seconds_played)
        if e.type == "complete":
            play.complete_event = True
        elif e.type == "not_for_me":
            play.not_for_me = True
        elif e.type == "skip":
            played = e.seconds_played or 0.0
            play.early_skip |= played < EARLY_SKIP_S
            play.unsatisfied_skip |= played < UNSATISFIED_SKIP_S
    return list(by_segment.values())


def _rate(numerator: int, denominator: int) -> MetricValue:
    return MetricValue(numerator / denominator if denominator else None, denominator)


def _mean(values: Sequence[float]) -> MetricValue:
    return MetricValue(fmean(values) if values else None, len(values))


def drive_metrics(drives: Sequence[Drive], durations_ms: dict[uuid.UUID, int]) -> dict:
    """Every metric that is computed from the day's drives alone."""
    per_drive = [plays(d, durations_ms) for d in drives]
    all_plays = [p for ps in per_drive for p in ps]

    satisfied_minutes = [
        sum(p.listened_seconds for p in ps if p.satisfied) / 60 for ps in per_drive
    ]

    to_first_completion = []
    for ps in per_drive:
        first = next((i for i, p in enumerate(ps) if p.completed), None)
        if first is not None:
            to_first_completion.append(float(first))

    events = [e for d in drives for e in d.events]
    touches = sum(
        1 for e in events if e.metadata.get("input") == "touch" and e.vehicle_moving is True
    )
    drive_hours = sum(_drive_hours(d) for d in drives)
    commands = [e for e in events if e.type == "voice_command"]
    succeeded = sum(1 for e in commands if e.metadata.get("success") is True)

    return {
        M.DRIVES: MetricValue(float(len(drives)), len(drives)),
        M.SATISFIED_MINUTES_PER_DRIVE: _mean(satisfied_minutes),
        M.EARLY_SKIP_RATE: _rate(sum(p.early_skip for p in all_plays), len(all_plays)),
        M.COMPLETION_RATE: _rate(sum(p.completed for p in all_plays), len(all_plays)),
        M.SEGMENTS_TO_FIRST_COMPLETION: _mean(to_first_completion),
        M.SCREEN_TOUCHES_PER_DRIVE_HOUR: MetricValue(
            touches / drive_hours if drive_hours else None,
            sum(1 for d in drives if d.ended_at is not None),
        ),
        M.VOICE_COMMAND_SUCCESS_RATE: _rate(succeeded, len(commands)),
    }


def _drive_hours(drive: Drive) -> float:
    if drive.ended_at is None or drive.ended_at <= drive.started_at:
        return 0.0
    return min((drive.ended_at - drive.started_at).total_seconds() / 3600, MAX_SESSION_HOURS)


def week4_cohort_day(day: date) -> date:
    """Sign-up day (4 weeks before `day`) whose week-4 windows have all closed by `day`'s end.

    Each user's window is [sign-up + 21 days, sign-up + 28 days); for anyone who signed up
    on day - 28 that ends no later than midnight after `day`.
    """
    return day - timedelta(days=7 * RETENTION_WEEK)


def week4_retention(
    signups: dict[uuid.UUID, datetime], session_starts: Iterable[tuple[uuid.UUID, datetime]]
) -> MetricValue:
    """Share of a sign-up cohort with a drive 21-28 days after their own sign-up time."""
    starts: dict[uuid.UUID, list[datetime]] = defaultdict(list)
    for user_id, started_at in session_starts:
        starts[user_id].append(started_at)
    window = (timedelta(days=7 * (RETENTION_WEEK - 1)), timedelta(days=7 * RETENTION_WEEK))
    retained = sum(
        1
        for user_id, signed_up in signups.items()
        if any(window[0] <= s - signed_up < window[1] for s in starts[user_id])
    )
    return _rate(retained, len(signups))
