"""GET /feed: the next ranked batch of segments for a drive session (task 17).

Ranking is `podtok_ranking.feed.FeedRanker` (task 16). Responses are cached for 60 s per
(user, session, request); see `feed_cache`. Every request is recorded in `feed_requests`
for metrics.
"""

import hashlib
import json
import logging
import time
import uuid
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel

from podtok_api.deps import CurrentUser, DbSession
from podtok_api.feed_cache import FeedCache, get_feed_cache
from podtok_api.rate_limit import RateLimiter, get_rate_limiter
from podtok_api.routers.sessions import get_owned_session
from podtok_core.db import FeedRequest
from podtok_ranking.feed import FeedRanker

log = logging.getLogger(__name__)
router = APIRouter(tags=["feed"])

DEFAULT_LIMIT = 10
MAX_LIMIT = 20
MAX_EXCLUDE = 200
FEEDS_PER_MINUTE = 60
EMBEDDING_DECIMALS = 5  # ~3.5 KB of JSON per segment; plenty for cosine on the device


class FeedSegment(BaseModel):
    id: uuid.UUID
    episode_id: uuid.UUID
    show_id: uuid.UUID
    show_name: str
    artwork_url: str | None
    title: str | None
    topics: list[str]
    start_ms: int  # where the segment sits in its episode
    end_ms: int
    duration_ms: int
    audio_url: str
    intro_audio_url: str
    embedding: list[float]
    slot: str  # "ranked" or "exploration"


class FeedOut(BaseModel):
    session_id: uuid.UUID
    segments: list[FeedSegment]


@lru_cache
def get_feed_ranker() -> FeedRanker:
    """One ranker per process: it caches topic embeddings for 10 minutes."""
    return FeedRanker()


def _parse_uuid(value: str, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(value.strip())
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid {what}: {value!r}") from None


def _parse_exclude(raw: str | None) -> set[uuid.UUID]:
    parts = [p for p in (raw or "").split(",") if p.strip()]
    if len(parts) > MAX_EXCLUDE:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"exclude holds at most {MAX_EXCLUDE} segment ids"
        )
    return {_parse_uuid(p, "segment id in exclude") for p in parts}


def _request_key(limit: int, exclude: set[uuid.UUID]) -> str:
    digest = hashlib.sha256(",".join(sorted(str(e) for e in exclude)).encode()).hexdigest()
    return f"{limit}:{digest[:32]}"


@router.get("/feed", response_model=FeedOut)
def get_feed(
    db: DbSession,
    user: CurrentUser,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    cache: Annotated[FeedCache, Depends(get_feed_cache)],
    ranker: Annotated[FeedRanker, Depends(get_feed_ranker)],
    session_id: Annotated[str | None, Query(description="the drive session (required)")] = None,
    exclude: Annotated[
        str | None, Query(description="comma-separated segment ids the client already holds")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> Response:
    started = time.perf_counter()
    if not session_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "session_id is required")
    drive = get_owned_session(db, user, _parse_uuid(session_id, "session_id"))
    excluded = _parse_exclude(exclude)
    if not limiter.hit(f"feed:{user.id}", FEEDS_PER_MINUTE, 60):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Feed rate limit exceeded",
            headers={"Retry-After": "60"},
        )

    key = _request_key(limit, excluded)
    body = cache.get(user.id, drive.id, key)
    if body is not None:
        segment_ids = [s["id"] for s in json.loads(body)["segments"]]
        _record(db, user.id, drive.id, segment_ids, limit, None, None, True, started)
        db.commit()
        return Response(body, media_type="application/json")

    result = ranker.generate(db, user.id, session_id=drive.id, exclude=excluded, limit=limit)
    out = FeedOut(
        session_id=drive.id,
        segments=[
            FeedSegment(
                id=i.id,
                episode_id=i.episode_id,
                show_id=i.show_id,
                show_name=i.show_title,
                artwork_url=i.artwork_url,
                title=i.title,
                topics=i.topics,
                start_ms=i.start_ms,
                end_ms=i.end_ms,
                duration_ms=i.duration_ms,
                audio_url=i.audio_url,
                intro_audio_url=i.intro_audio_url,
                embedding=[round(x, EMBEDDING_DECIMALS) for x in i.embedding],
                slot=i.slot,
            )
            for i in result.items
        ],
    )
    body = out.model_dump_json()
    latency = _record(
        db,
        user.id,
        drive.id,
        [s.id for s in out.segments],
        limit,
        result.candidates,
        result.listener,
        False,
        started,
    )
    db.commit()  # the feed request, and the listener embedding if it was refreshed
    cache.put(user.id, drive.id, key, body)
    log.info(
        "feed user=%s session=%s items=%d candidates=%d listener=%s %.1f ms %s",
        user.id,
        drive.id,
        len(out.segments),
        result.candidates,
        result.listener,
        latency,
        result.timings_ms,
    )
    return Response(body, media_type="application/json")


def _record(
    db, user_id, session_id, segment_ids, limit, candidates, listener, cache_hit, started
) -> float:
    latency = (time.perf_counter() - started) * 1000
    db.add(
        FeedRequest(
            user_id=user_id,
            session_id=session_id,
            segment_ids=[uuid.UUID(str(s)) for s in segment_ids],
            requested=limit,
            candidates=candidates,
            listener=listener,
            cache_hit=cache_hit,
            latency_ms=round(latency, 2),
        )
    )
    return latency
