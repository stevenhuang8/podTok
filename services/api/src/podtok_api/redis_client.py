from functools import lru_cache

import redis

from podtok_core import get_settings


@lru_cache
def get_redis() -> redis.Redis:
    """Process-wide Redis client (connection-pooled)."""
    return redis.Redis.from_url(get_settings().redis_url, socket_timeout=2)
