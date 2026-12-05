"""Short-lived cache of generated feeds, so a client retry doesn't rank again.

Feeds are cached per (user, session) for 60 s, one entry per distinct request (limit and
exclude list), so a refetch after a skip, which sends a longer exclude list, is never
answered with the feed from before the skip. New events for a session drop its entries
(`POST /events` calls `invalidate`), because a skip or a finish changes the ranking.
"""

import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Protocol

import redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from podtok_api.redis_client import get_redis
from podtok_core.db import FeedRequest

log = logging.getLogger(__name__)

FEED_TTL_S = 60


class FeedCache(Protocol):
    def get(self, user_id: uuid.UUID, session_id: uuid.UUID, request_key: str) -> str | None: ...

    def put(
        self, user_id: uuid.UUID, session_id: uuid.UUID, request_key: str, body: str
    ) -> None: ...

    def invalidate(self, user_id: uuid.UUID, session_ids: set[uuid.UUID]) -> None: ...


def _key(user_id: uuid.UUID, session_id: uuid.UUID) -> str:
    return f"feed:{user_id}:{session_id}"


class RedisFeedCache:
    """One Redis hash per (user, session): field = request key, value = response JSON.

    Fails open: if Redis is down, feeds are just generated every time.
    """

    def __init__(self, client: redis.Redis, ttl_s: int = FEED_TTL_S):
        self.client = client
        self.ttl_s = ttl_s

    def get(self, user_id, session_id, request_key):
        try:
            value = self.client.hget(_key(user_id, session_id), request_key)
        except redis.RedisError:
            log.warning("feed cache unavailable", exc_info=True)
            return None
        return value.decode() if isinstance(value, bytes) else value

    def put(self, user_id, session_id, request_key, body):
        key = _key(user_id, session_id)
        try:
            pipe = self.client.pipeline()
            pipe.hset(key, request_key, body)
            # The hash expires 60 s after its first entry, so no entry outlives that.
            pipe.expire(key, self.ttl_s, nx=True)
            pipe.execute()
        except redis.RedisError:
            log.warning("feed cache unavailable", exc_info=True)

    def invalidate(self, user_id, session_ids):
        if not session_ids:
            return
        try:
            self.client.delete(*(_key(user_id, s) for s in session_ids))
        except redis.RedisError:
            log.warning("feed cache unavailable; entries expire in %ss", self.ttl_s, exc_info=True)


class InMemoryFeedCache:
    """For tests and single-process development."""

    def __init__(self, ttl_s: float = FEED_TTL_S, clock=time.monotonic):
        self.ttl_s = ttl_s
        self.clock = clock
        self.entries: dict[str, tuple[float, dict[str, str]]] = {}

    def get(self, user_id, session_id, request_key):
        created, fields = self.entries.get(_key(user_id, session_id), (0.0, {}))
        if self.clock() - created >= self.ttl_s:
            return None
        return fields.get(request_key)

    def put(self, user_id, session_id, request_key, body):
        key = _key(user_id, session_id)
        created, fields = self.entries.get(key, (self.clock(), {}))
        if self.clock() - created >= self.ttl_s:
            created, fields = self.clock(), {}
        fields[request_key] = body
        self.entries[key] = (created, fields)

    def invalidate(self, user_id, session_ids):
        for s in session_ids:
            self.entries.pop(_key(user_id, s), None)


def invalidate_user_feeds(db: Session, cache: FeedCache, user_id: uuid.UUID) -> None:
    """Drop every cached feed of this user, after a change that affects all of them
    (family mode, interests). Only sessions with a feed request in the last TTL can have
    entries, and `feed_requests` records those."""
    since = datetime.now(UTC) - timedelta(seconds=FEED_TTL_S + 5)
    sessions = set(
        db.scalars(
            select(FeedRequest.session_id)
            .where(FeedRequest.user_id == user_id, FeedRequest.created_at >= since)
            .distinct()
        )
    )
    if sessions:
        cache.invalidate(user_id, sessions)


@lru_cache
def get_feed_cache() -> FeedCache:
    return RedisFeedCache(get_redis())
