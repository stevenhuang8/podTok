"""Publishing accepted playback events to the Redis stream read by online feature jobs."""

import json
import logging
from collections.abc import Sequence
from functools import lru_cache
from typing import Any, Protocol

import redis

from podtok_api.redis_client import get_redis

log = logging.getLogger(__name__)

EVENTS_STREAM = "events:stream"
# Approximate cap; Postgres playback_events is the durable record.
EVENTS_STREAM_MAXLEN = 1_000_000


class EventPublisher(Protocol):
    def publish(self, events: Sequence[dict[str, Any]]) -> None: ...


class RedisEventPublisher:
    def __init__(self, client: redis.Redis, stream: str = EVENTS_STREAM):
        self.client = client
        self.stream = stream

    def publish(self, events: Sequence[dict[str, Any]]) -> None:
        if not events:
            return
        try:
            pipe = self.client.pipeline(transaction=False)
            for event in events:
                pipe.xadd(
                    self.stream,
                    {"event": json.dumps(event, default=str)},
                    maxlen=EVENTS_STREAM_MAXLEN,
                    approximate=True,
                )
            pipe.execute()
        except redis.RedisError:
            # Events are already committed to Postgres; online features catch up from there.
            log.warning(
                "could not publish %d events to %s", len(events), self.stream, exc_info=True
            )


class InMemoryEventPublisher:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def publish(self, events: Sequence[dict[str, Any]]) -> None:
        self.events.extend(events)


@lru_cache
def get_event_publisher() -> EventPublisher:
    return RedisEventPublisher(get_redis())
