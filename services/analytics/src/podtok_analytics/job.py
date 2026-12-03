"""Load a day's data from Postgres, compute the metrics and upsert them into daily_metrics."""

import logging
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from podtok_analytics.metrics import (
    Drive,
    Event,
    MetricValue,
    drive_metrics,
    week4_cohort_day,
    week4_retention,
)
from podtok_analytics.metrics import M as Metric
from podtok_core.db import DailyMetric, DriveSession, PlaybackEvent, Segment, User

log = logging.getLogger(__name__)


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=UTC)
    return start, start + timedelta(days=1)


def load_drives(db: Session, day: date) -> tuple[list[Drive], dict]:
    """Drives started on `day` (UTC) with all their events, and their segments' durations."""
    start, end = _day_bounds(day)
    sessions = db.scalars(
        select(DriveSession).where(DriveSession.started_at >= start, DriveSession.started_at < end)
    ).all()
    drives = {s.id: Drive(s.id, s.started_at, s.ended_at, []) for s in sessions}
    if not drives:
        return [], {}
    rows = db.scalars(select(PlaybackEvent).where(PlaybackEvent.session_id.in_(drives)))
    segment_ids = set()
    for e in rows:
        drives[e.session_id].events.append(
            Event(
                type=e.type.value,
                ts=e.ts,
                segment_id=e.segment_id,
                seconds_played=e.seconds_played,
                vehicle_moving=e.vehicle_moving,
                metadata=e.metadata_ or {},
            )
        )
        if e.segment_id:
            segment_ids.add(e.segment_id)
    durations = (
        dict(
            db.execute(
                select(Segment.id, Segment.duration_ms).where(Segment.id.in_(segment_ids))
            ).all()
        )
        if segment_ids
        else {}
    )
    return list(drives.values()), durations


def compute_week4_retention(db: Session, day: date) -> MetricValue:
    cohort_start, cohort_end = _day_bounds(week4_cohort_day(day))
    signups = dict(
        db.execute(
            select(User.id, User.created_at).where(
                User.created_at >= cohort_start, User.created_at < cohort_end
            )
        ).all()
    )
    if not signups:
        return MetricValue(None, 0)
    window_end = cohort_end + timedelta(days=28)
    starts = db.execute(
        select(DriveSession.user_id, DriveSession.started_at).where(
            DriveSession.user_id.in_(signups),
            DriveSession.started_at >= cohort_start + timedelta(days=21),
            DriveSession.started_at < window_end,
        )
    ).all()
    return week4_retention(signups, [tuple(r) for r in starts])


def compute_day(db: Session, day: date) -> dict[str, MetricValue]:
    drives, durations = load_drives(db, day)
    metrics = drive_metrics(drives, durations)
    metrics[Metric.WEEK4_RETENTION] = compute_week4_retention(db, day)
    return metrics


def store_day(db: Session, day: date, metrics: dict[str, MetricValue]) -> None:
    stmt = insert(DailyMetric).values(
        [
            {"day": day, "metric": name, "value": m.value, "sample_size": m.sample_size}
            for name, m in metrics.items()
        ]
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=["day", "metric"],
            set_={
                "value": stmt.excluded.value,
                "sample_size": stmt.excluded.sample_size,
                "computed_at": func.now(),
            },
        )
    )


def run(db: Session, days: list[date]) -> dict[date, dict[str, MetricValue]]:
    results = {}
    for day in days:
        metrics = compute_day(db, day)
        store_day(db, day, metrics)
        log.info("computed %d metrics for %s", len(metrics), day)
        results[day] = metrics
    return results
