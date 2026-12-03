# Task 15: Event logging with batching and idempotency

**Status:** done · **Commit:** `1ccd222` · **Depends on:** 14

## What was built

`POST /events` with `{events: [{id, session_id?, segment_id?, type, position_ms?,
seconds_played?, vehicle_moving?, ts, metadata?}]}` (1–100 events). It returns
`{accepted, inserted, duplicates}`.

## How

1. Validate each event. `type` must be one of the `EventType` values. `ts` must include a
   timezone. `position_ms` and `seconds_played` must be ≥ 0. `metadata` must be ≤ 4 KB as
   JSON.
2. Drop repeats within the batch, by id.
3. Rate limit: 1000 events per user per hour. Each event counts as one; the limiter gained a
   `cost` argument for this.
4. Every `session_id` must belong to the user, otherwise the whole batch gets a 400.
5. `INSERT … ON CONFLICT (id) DO NOTHING RETURNING id` tells newly stored events apart from
   re-sends.
6. For each new `complete` event, add 1 to `segments.listen_count`.
7. Commit, then publish the new events (sorted by device `ts`) to the Redis stream
   `events:stream` (`XADD`, approximate `MAXLEN` of 1M).

- **New modules:**
  - `routers/events.py`;
  - `event_stream.py` (`RedisEventPublisher`, `InMemoryEventPublisher`,
    `get_event_publisher`);
  - `redis_client.py` (one shared client, now also used by the rate limiter).
- **Tests (`test_events.py`):**
  - storing and publishing a mixed batch (including session-level events with no segment);
  - re-send idempotency (duplicates not re-published);
  - `listen_count` counted once; unknown segment handling;
  - unknown or foreign session rejected with nothing written;
  - event without a session; invalid-field 422s; batch-size limits; hourly limit;
  - auth; the real Redis stream write; Redis-down tolerance.

## Decisions

- **Unknown session → 400 for the whole batch; unknown segment → keep the event.** A bad
  session id is a client bug or misuse. A missing segment can happen legitimately, because the
  segment may have been removed while the phone was offline. Rejecting the batch would make
  the device retry forever, so the event is stored with `segment_id = null` and
  `metadata.unknown_segment_id`.
- **`session_id` is optional**, so events can be logged outside a drive (e.g. a survey answer
  or library playback).
- **Postgres is the source of truth; Redis is best-effort.** Publishing happens after commit
  and only logs a warning if Redis fails. Online feature jobs can catch up from
  `playback_events`.
- **Only newly stored events are published and counted**, so a re-sent batch has no side
  effects.
- **`listen_count` is incremented here**, which the spec didn't ask for. Nothing else updated
  it, and the "popular" retrieval source in task 16 ranks by it.
- **A batch over 100 events → 422**, rather than accepting it in pages.
- **Duplicates count against the rate limit** (it's checked before the insert). That keeps
  the check simple. A device re-sending a lot is rare and still bounded.
- **The `user_id` of a stored event always comes from the token**, never from the client.

## Environment finding

During the uvicorn smoke test the stream didn't grow. The cause was a Homebrew Redis on
`127.0.0.1:6379` shadowing the Docker Redis, so the API was writing to Homebrew's. The code was
fine. `make check-infra` now runs `infra/check_redis_target.py` to catch this (see the
README).
