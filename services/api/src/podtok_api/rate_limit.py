"""Fixed-window rate limiting, backed by Redis."""

import logging
import time
from functools import lru_cache
from typing import Protocol

import redis

from podtok_core import get_settings

log = logging.getLogger(__name__)


class RateLimiter(Protocol):
    def hit(self, key: str, limit: int, window_s: int) -> bool:
        """Count one attempt for `key`; return False once `limit` is exceeded in the window."""
        ...


class RedisRateLimiter:
    def __init__(self, client: redis.Redis):
        self.client = client

    def hit(self, key: str, limit: int, window_s: int) -> bool:
        redis_key = f"ratelimit:{key}"
        try:
            pipe = self.client.pipeline()
            pipe.incr(redis_key)
            pipe.expire(redis_key, window_s, nx=True)
            count, _ = pipe.execute()
        except redis.RedisError:
            # Fail open: an outage of the limiter should not lock everyone out.
            log.warning("rate limiter unavailable; allowing %s", key, exc_info=True)
            return True
        return int(count) <= limit


class InMemoryRateLimiter:
    """For tests and single-process development."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.windows: dict[str, tuple[float, int]] = {}

    def hit(self, key: str, limit: int, window_s: int) -> bool:
        now = self.clock()
        start, count = self.windows.get(key, (now, 0))
        if now - start >= window_s:
            start, count = now, 0
        self.windows[key] = (start, count + 1)
        return count + 1 <= limit


@lru_cache
def get_rate_limiter() -> RateLimiter:
    return RedisRateLimiter(redis.Redis.from_url(get_settings().redis_url))
