"""Batched playback-event upload from the device.

The app queues events while offline and uploads them in batches. Each event carries an id
generated on the device, so re-sending a batch after a dropped response is harmless.
"""

import json
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AwareDatetime, BaseModel, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from podtok_api.deps import CurrentUser, DbSession
from podtok_api.event_stream import EventPublisher, get_event_publisher
from podtok_api.feed_cache import FeedCache, get_feed_cache
from podtok_api.rate_limit import RateLimiter, get_rate_limiter
from podtok_core.db import DriveSession, EventType, PlaybackEvent, Segment

router = APIRouter(tags=["events"])

MAX_BATCH = 100
MAX_METADATA_BYTES = 4096
EVENTS_PER_HOUR = 1000


class EventIn(BaseModel):
    id: uuid.UUID
    session_id: uuid.UUID | None = None
    segment_id: uuid.UUID | None = None
    type: EventType
    position_ms: int | None = Field(default=None, ge=0)
    seconds_played: float | None = Field(default=None, ge=0)
    vehicle_moving: bool | None = None
    ts: AwareDatetime
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def _metadata_small(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(v, default=str)) > MAX_METADATA_BYTES:
            raise ValueError(f"metadata must be at most {MAX_METADATA_BYTES} bytes as JSON")
        return v


class EventBatch(BaseModel):
    events: list[EventIn] = Field(min_length=1, max_length=MAX_BATCH)


class EventBatchResult(BaseModel):
    accepted: int  # events in the batch that are now stored (new + already stored)
    inserted: int  # events stored for the first time by this request
    duplicates: int


def _stream_payload(row: dict[str, Any]) -> dict[str, Any]:
    """JSON-ready copy of a stored event for the Redis stream."""
    out = dict(row)
    for key in ("id", "session_id", "user_id", "segment_id"):
        out[key] = str(out[key]) if out[key] else None
    out["type"] = row["type"].value
    out["ts"] = row["ts"].isoformat()
    return out


@router.post("/events")
def ingest_events(
    body: EventBatch,
    db: DbSession,
    user: CurrentUser,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    publisher: Annotated[EventPublisher, Depends(get_event_publisher)],
    feed_cache: Annotated[FeedCache, Depends(get_feed_cache)],
) -> EventBatchResult:
    events = list({e.id: e for e in body.events}.values())  # drop in-batch repeats

    if not limiter.hit(f"events:{user.id}", EVENTS_PER_HOUR, 3600, cost=len(events)):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Event rate limit exceeded",
            headers={"Retry-After": "3600"},
        )

    session_ids = {e.session_id for e in events if e.session_id}
    if session_ids:
        owned = set(
            db.scalars(
                select(DriveSession.id).where(
                    DriveSession.id.in_(session_ids), DriveSession.user_id == user.id
                )
            )
        )
        if bad := session_ids - owned:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Unknown session ids: {sorted(str(s) for s in bad)}",
            )

    # A segment may have been removed while the device was offline: keep the event, drop the
    # reference, and remember which id it was.
    segment_ids = {e.segment_id for e in events if e.segment_id}
    known_segments = (
        set(db.scalars(select(Segment.id).where(Segment.id.in_(segment_ids))))
        if segment_ids
        else set()
    )

    rows = []
    for e in events:
        metadata = dict(e.metadata)
        segment_id = e.segment_id
        if segment_id and segment_id not in known_segments:
            metadata["unknown_segment_id"] = str(segment_id)
            segment_id = None
        rows.append(
            {
                "id": e.id,
                "session_id": e.session_id,
                "user_id": user.id,
                "segment_id": segment_id,
                "type": e.type,
                "position_ms": e.position_ms,
                "seconds_played": e.seconds_played,
                "vehicle_moving": e.vehicle_moving,
                "ts": e.ts,
                "metadata": metadata,
            }
        )

    inserted_ids = set(
        db.scalars(
            insert(PlaybackEvent)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["id"])
            .returning(PlaybackEvent.id)
        )
    )
    new_rows = [r for r in rows if r["id"] in inserted_ids]

    completed = [r["segment_id"] for r in new_rows if r["type"] is EventType.COMPLETE]
    for segment_id in filter(None, completed):
        db.execute(
            update(Segment)
            .where(Segment.id == segment_id)
            .values(listen_count=Segment.listen_count + 1)
        )
    db.commit()

    # A skip or a finish changes the next feed: drop the sessions' cached feeds.
    feed_cache.invalidate(user.id, {r["session_id"] for r in new_rows if r["session_id"]})
    publisher.publish([_stream_payload(r) for r in sorted(new_rows, key=lambda r: r["ts"])])
    return EventBatchResult(
        accepted=len(events), inserted=len(new_rows), duplicates=len(events) - len(new_rows)
    )
