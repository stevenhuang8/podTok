"""Fixed-window rate limiting, backed by Redis."""

import logging
import time
from functools import lru_cache
from typing import Protocol

import redis

from podtok_api.redis_client import get_redis

log = logging.getLogger(__name__)


class RateLimiter(Protocol):
    def hit(self, key: str, limit: int, window_s: int, cost: int = 1) -> bool:
        """Count `cost` units for `key`; return False once `limit` is exceeded in the window."""
        ...


class RedisRateLimiter:
    def __init__(self, client: redis.Redis):
        self.client = client

    def hit(self, key: str, limit: int, window_s: int, cost: int = 1) -> bool:
        redis_key = f"ratelimit:{key}"
        try:
            pipe = self.client.pipeline()
            pipe.incrby(redis_key, cost)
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

    def hit(self, key: str, limit: int, window_s: int, cost: int = 1) -> bool:
        now = self.clock()
        start, count = self.windows.get(key, (now, 0))
        if now - start >= window_s:
            start, count = now, 0
        self.windows[key] = (start, count + cost)
        return count + cost <= limit


@lru_cache
def get_rate_limiter() -> RateLimiter:
    return RedisRateLimiter(get_redis())
