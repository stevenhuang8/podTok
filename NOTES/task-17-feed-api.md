# Task 17: Feed API endpoint

**Status:** done · **Depends on:** 16

## What was built

`GET /feed?session_id=&exclude=&limit=` returns `{session_id, segments: [...]}`.

- **Each segment has:** `id, episode_id, show_id, show_name, artwork_url, title, topics,
  duration_ms, audio_url, intro_audio_url, embedding` (384 floats, rounded to 5 decimals),
  and `slot` (`ranked` or `exploration`).
- **`limit`:** 1–20, default 10; anything else is a 422.
- **Errors:**
  - **400:** `session_id` missing or malformed, a bad id in `exclude`, or more than 200
    excluded ids;
  - **404:** unknown session;
  - **403:** someone else's session;
  - **401:** no token;
  - **429:** more than 60 feeds per minute.
- **Ended sessions still get a feed** (for library use). An empty catalog gives
  `segments: []`.

| Where | What |
| --- | --- |
| `podtok_api/routers/feed.py` | The route. One `FeedRanker` per process (`get_feed_ranker`). |
| `podtok_api/feed_cache.py` | `RedisFeedCache` (fails open), `InMemoryFeedCache` for tests, `get_feed_cache` |
| `podtok_api/routers/events.py` | New events for a session drop that session's cached feeds |
| Migration `0668302b804c` | `feed_requests`: one row per request |
| `podtok-api` dependencies | gains `podtok-ranking` (workspace) |
| `apps/mobile/src/api` | `FeedSegment` / `Feed` types and `fetchFeed()` (used by task 21) |

### `feed_requests` columns

`user_id, session_id, segment_ids` (in order), `requested` (the limit), `candidates`,
`listener` (what the listener embedding came from), `cache_hit`, `latency_ms`,
`created_at`. Indexed on `created_at` and `(user_id, created_at)`. Grafana can chart p95
latency and the cache hit rate from it.

## Decisions

- **The cache key includes the request, not only (user, session).**
  - The spec caches per (user, session) for 60 s. A refetch after a skip sends a longer
    `exclude`, and must not get the pre-skip feed.
  - So each (user, session) has one Redis hash that expires 60 s after its first entry.
    Its fields are keyed by `limit` + a hash of the sorted exclude list.
  - **`POST /events` deletes the hash** for every session that got new events, so even a
    retry with identical parameters reflects a skip.
  - **Not invalidated:** onboarding changes and events without a session wait out the
    60 s.
- **"Log feed generation event (for metrics)"** is a table row, not a `playback_events`
  row. `playback_events.type` is a listener-action enum, and the analytics job reads it.
  Each request also writes one INFO log line with the ranker's timings.
- **Retention:** `feed_requests` grows by one row per feed request. Add a retention job (or
  partitioning) before real traffic.
- **The embedding is a JSON float array, not base64.** It is simpler for the app, and at 5
  decimals about 3.5 KB per segment (35 KB per feed of 10).
- **Rate limit 60/min per user.** That is far above normal use (one feed per few
  segments), but it stops a looping client.
- **The commit happens before the cache write,** so a cached response never refers to a
  rolled-back state. The commit covers the `feed_requests` row and any listener-embedding
  refresh.

## Bug found in task 10's `nearest_segments`

Its SQL didn't exclude segments with a NULL embedding. With the HNSW index this never
showed, because the index holds no NULLs. In one test ordering the planner chose a plain
scan, and an approved segment without an embedding came back with a NULL distance
(`TypeError` in `float(None)`). The query, and `explain_nearest`, now add
`s.embedding IS NOT NULL`. That still implies the partial index's predicate, and the
index-usage test still passes.

## Bug found in the ingest work queue (tasks 4–9)

Once the feed tests were added, the full suite failed in about 2 runs out of 3, at
`test_claimed_episodes_are_not_claimed_twice`: `claim_batch(db, 1)` returned two episodes.
The cause is the claim query used by transcription (`transcribe/worker.py`) and every
other stage (`jobqueue.Stage.claim`):

    UPDATE … WHERE id IN (SELECT id … ORDER BY … LIMIT n FOR UPDATE SKIP LOCKED)

- **Why it over-claims:** Postgres may plan the IN-subquery as the inner side of a nested
  loop and run it again for each outer row. A re-run skips rows this statement already
  locked or updated and takes the next ones, so more than `n` rows are claimed.
- **Why it was intermittent:** whether it happens depends on table statistics and UUID
  order. The feed tests' bulk inserts changed the statistics enough to expose it.
- **The fix:** the candidates are now chosen once, in a `WITH claimable AS MATERIALIZED
  (… FOR UPDATE SKIP LOCKED)` CTE, which the UPDATE joins.
- **The effect in production was mild:** a worker could take a bigger batch than asked.
  Each row was still claimed by only one worker.
- **No regression test.** I couldn't force the bad plan on demand, even with planner
  settings disabled, so no test was kept. The evidence is repeated full-suite runs: 6
  failures in 9 runs before the fix, 4 passes out of 4 after (423 tests each).

## Verification

- **21 API tests (`test_feed.py`):**
  - all fields, 10 items, no back-to-back shows, and the `feed_requests` row (cold start →
    `listener = none`);
  - the feed follows onboarding interests;
  - exclude;
  - limit 3 / 20, and 0 / 21 / "ten" give 422;
  - `session_id` missing / malformed / unknown / someone else's, and no auth;
  - bad or too-long exclude lists; spaces and empty items are tolerated;
  - an ended session; an empty catalog; family mode;
  - a retry served from the cache (the ranker isn't called, `cache_hit` is recorded); a
    different exclude or limit ranks again;
  - a skip posted to `/events` invalidates, so the next feed drops the skipped segment;
  - in-memory TTL; the rate limit;
  - p95 < 300 ms uncached;
  - the real Redis round trip (TTL, per-session invalidation); fails open when Redis is down.
- **Smoke test with uvicorn** on the dev database and Redis:
  - sign up and start a session;
  - `GET /feed` → 200 (empty catalog), 31 ms uncached and 1.4 ms on the cached retry, both
    recorded in `feed_requests`;
  - without `session_id` → 400.
- **Mobile:** `npm run check` passes (types and `fetchFeed` compile and lint).
