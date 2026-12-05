# Implementation notes

One file per Task Master task: what was built, how, and the decisions made along the way.
Task specs live in `.taskmaster/tasks/tasks.json` (`npx task-master show <id>`).

| Task | Title | Commit | Notes |
| --- | --- | --- | --- |
| 4 | Speech-to-text transcription (option C) | `91ad1b3` | [task-04-transcription.md](task-04-transcription.md) |
| 5 | Topic-shift segmentation | `0afa3a3` | [task-05-segmentation.md](task-05-segmentation.md) |
| 6 | Segment enrichment | `b5a56c4` | [task-06-enrichment.md](task-06-enrichment.md) |
| 7 | Safety checks and human review queue | `3b69daf` | [task-07-safety-review.md](task-07-safety-review.md) |
| 8 | Spoken intros and TTS | `65b95b6` | [task-08-intros.md](task-08-intros.md) |
| 9 | Segment audio: loudness and Opus | `834706a` | [task-09-segment-audio.md](task-09-segment-audio.md) |
| 10 | ANN retrieval in pgvector | `720f012` | [task-10-ann-retrieval.md](task-10-ann-retrieval.md) |
| 11 | Seed backfill tooling (run pending) | `7a6d7bc` | [task-11-seed-backfill.md](task-11-seed-backfill.md) |
| 16 | Feed retrieval and heuristic ranker | `7a6d7bc` | [task-16-feed-ranker.md](task-16-feed-ranker.md) |
| 17 | Feed API (`GET /feed`) | `549942e` | [task-17-feed-api.md](task-17-feed-api.md) |
| 12 | Authentication (sign-up, sign-in) | `6441524` | [task-12-auth.md](task-12-auth.md) |
| 13 | Topics and onboarding | `aefa506` | [task-13-topics-onboarding.md](task-13-topics-onboarding.md) |
| 14 | Drive session management | `69c04a5` | [task-14-drive-sessions.md](task-14-drive-sessions.md) |
| 15 | Event logging | `1ccd222` | [task-15-events.md](task-15-events.md) |
| 18 | Keep-going and library | `f7d533f` | [task-18-keep-going-library.md](task-18-keep-going-library.md) |
| 24 | Analytics pipeline (v1 metrics) | `081f804` | [task-24-analytics.md](task-24-analytics.md) |
| 19 | Mobile app setup and navigation | `df47519` | [task-19-mobile-setup.md](task-19-mobile-setup.md) |
| 20 | Mobile onboarding flow | `7d6e204` | [task-20-mobile-onboarding.md](task-20-mobile-onboarding.md) |
| 21 | Mobile feed player | `ffd31b7` | [task-21-mobile-player.md](task-21-mobile-player.md) |
| 22 | On-device rerank after skips | (not committed yet) | [task-22-on-device-rerank.md](task-22-on-device-rerank.md) |
| 23 | Mobile library and settings | (not committed yet) | [task-23-library-settings.md](task-23-library-settings.md) |

## Status of the rest (2026-12-04)

- Tasks 1–3 were done earlier (`017e6a4`).
- **Task 4 is done with option C:** Deepgram (hosted, the default) and faster-whisper +
  pyannote (local), switched with `STT_BACKEND`. To transcribe real episodes, set
  `DEEPGRAM_API_KEY`, or install the local extras (and `HF_TOKEN` for speaker labels).
- **Task 5 is done:** MiniLM topic shifts, 3–15 minute cuts, a Claude context check and
  titles (`ANTHROPIC_API_KEY`; a phrase-list fallback without it).
- **Task 6 is done:** topics, entities, needs-visuals and cut quality (one Claude call,
  cached), embedding, explicit flag, pace, loudness and audio quality (PyAV).
- **Task 7 is done:** a Claude policy check per segment (7 categories, scores with evidence),
  auto-approval into the test pool, and a review queue with an HTML tool at
  `/admin/review` (`users.is_admin`, granted with `podtok-admin`).
  **To revisit:** switching the check to OpenAI Moderation or Perspective (see the task 7
  notes).
- **Task 8 is done:** "Show: topic, N minutes." intros (Claude topic, code-assembled), OpenAI
  TTS by default or local Piper (`TTS_BACKEND`), Ogg Opus in S3 under `intros/`, cached by
  content. OpenAI TTS hasn't been run for real (no `OPENAI_API_KEY` here); Piper has.
- **Task 9 is done:** approved segments are cut, normalized to -16 LUFS (true peak ≤ -1.5
  dBTP), encoded Opus 48 kbps and uploaded to `segments/{id}.opus`.
- **Task 10 is done:** a partial HNSW index over servable segments,
  `podtok_ranking.retrieval.nearest_segments` (ef_search ≥ 200, iterative scan for filters),
  `make ann-bench`, and `make reindex`.
- **Task 11 tooling is built; the backfill hasn't run** (task stays in progress):
  `podtok-ingest seed load / cap / run / status / retry`, `make seed-load seed-run
  seed-status`, manifest format in `infra/seed/shows.example.toml`. RSS polling now queues
  only a new show's newest `RSS_BACKLOG_EPISODES` (10); the rest of the back catalog is
  stored as `skipped`. **Intro voice decided: Piper** (the `seed run` default).
- **Task 16 is done:** `podtok_ranking.feed.FeedRanker` (listener embedding, 4 retrieval
  sources, heuristic score, rerank rules, exploration slots); p95 70 ms at 20k segments.
  Feed serves only segments with an intro (settles the task 10 open item).
- **Task 17 is done:** `GET /feed` (session-checked, exclude list, limit 1–20), 60 s
  per-request cache in Redis invalidated by new session events, `feed_requests` metrics
  table, mobile `fetchFeed()`. Also fixed: the work queue's claim could take more rows
  than its limit (see the task 17 notes).
- **Task 21 is done (not run on a device):** the drive player: intro → segment, all
  controls, `play`/`complete`/feedback events queued in AsyncStorage, prefetch of the
  next 3, keep-going. `GET /feed` now also returns `start_ms`/`end_ms`.
- **Task 22 is done:** after a skip or not-for-me, queued segments similar to it
  (cosine above 0.6) move behind the rest; new batches are checked against recent skips.
- **Task 23 is done (not run on a device):** Library tab (resume, swipe to remove, pull to
  refresh) and Settings (family mode via new `PATCH /me`, interests, sign out, about,
  dev-only debug). Fixed: re-posting onboarding dropped subscription interests; family
  mode now clears cached feeds; queued events are stored per user.
- **Now unblocked:** 25 (end-to-end test).

## Still needed from you to run task 11 (seed backfill: 500 episodes from 50 shows)

1. **Which 50 shows, with rights confirmed:** write `infra/seed/shows.toml` (format in
   `infra/seed/shows.example.toml`; every show needs a `rights` note). Every segment of a
   `top_show` goes to human review (task 7), so decide how many top shows you can review
   (target 10).
2. **Speech-to-text engine** (`STT_BACKEND`, or `seed run --stt`):
   - Deepgram: about $100 for 500 episodes, fast, the best speaker labels; needs
     `DEEPGRAM_API_KEY`.
   - Local faster-whisper: free, but slow on this Mac (hours to days for 500 hour-long
     episodes); speaker labels need `HF_TOKEN`.

**Expected costs and follow-ups:**

- **Claude costs:** about $0.01–0.02 per segment each for segmentation, enrichment and
  moderation. For roughly 5,000 segments, that is about $100–200 in total
  (`ANTHROPIC_API_KEY`).
- **Storage:** about 350 KB per minute of segment audio; roughly 1–2 GB for the seed catalog.
- **After the backfill:** run `make reindex` (the HNSW graph is better built in bulk; task
  10), then re-check `make ann-bench`-style recall on real embeddings.

## Open items from earlier tasks

- **Task 7:** the moderation provider is to be revisited (OpenAI Moderation or Perspective;
  see the task 7 notes). The review page hasn't been clicked through in a browser.
- **Task 8:** OpenAI TTS hasn't been run for real, and nobody has listened to the intros by
  ear (whisper transcription stood in).
- **Task 9 / 21:** iOS's AVPlayer very likely can't play the Ogg Opus segments and
  intros; check first on a device, then switch to Opus-in-CAF or AAC (see the task 21
  notes). Real podcast files haven't been processed.
- **Task 10:** benchmarked on synthetic vectors only; re-check on real embeddings after
  task 11.
- **Task 22:** the similarity threshold (0.6) is provisional; calibrate it on real segments
  after task 11 (query in the task 22 notes).
- **Task 17:** `feed_requests` has no retention yet; add one before real traffic.
- **Task 23:** the privacy and terms links are placeholder `.invalid` URLs.
- **The mobile app has not been run on a device or simulator.** This machine has no Xcode,
  CocoaPods or Android SDK. Its Jest/tsc/ESLint checks pass (see task 19).

## Conventions for the mobile app

- Standalone npm project in `apps/mobile` (not an npm workspace). Run `npm run check`
  (typecheck + lint + Jest); CI runs the same.
- Tests render the whole `App`. `test-utils/fakeApi` replaces only axios's HTTP adapter.
  Native modules (AsyncStorage, safe area, document picker) are mocked in `jest.setup.js`,
  which also sets React Native's `FormData` as the global.
- API response types in `src/api/types.ts` mirror the FastAPI models; update both together.

## Conventions shared by all API tasks

- **Code layout:** routers in `services/api/src/podtok_api/routers/`, shared dependencies in
  `deps.py` (`DbSession`, `CurrentUser`). Models and migrations live in `packages/core`.
- **DB sessions:** `get_db` yields one session per request from `podtok_core.db.new_session()`
  (added in task 12 so the API doesn't reach into a private factory). Routes call
  `db.commit()` explicitly. Anything left uncommitted is rolled back when the session closes.
- **Tests:** `services/api/tests/conftest.py` overrides `get_db` with the rolled-back `db`
  fixture from `podtok_core.testing`. It also swaps in an in-memory rate limiter, an in-memory
  event publisher, and Apple/Google ID-token verifiers that use an RSA key generated for the
  test session. `auth_headers` / `other_auth_headers` sign up fresh users. Real Redis is
  exercised by a few tests that skip when Redis is down.
- **External services:** anything that talks to Redis or the providers sits behind a FastAPI
  dependency (`get_rate_limiter`, `get_event_publisher`, `get_oauth_verifiers`) so tests can
  override it. One process-wide Redis client is shared through `redis_client.get_redis()`.
- **Dependencies added to `podtok-api`:** `pyjwt[crypto]`, `bcrypt`, `email-validator`,
  `redis`, `python-multipart`, `defusedxml`.
- Each task was smoke-tested with uvicorn against the local Docker Postgres and Redis, as
  well as with pytest.

## Environment issue found

A Homebrew `redis-server` listens on `127.0.0.1:6379` and wins over the Docker port mapping,
so the API was talking to Homebrew's Redis, not the container. `make check-infra` now runs
`infra/check_redis_target.py`, which compares the `run_id` of the Redis that `REDIS_URL`
reaches with the container's, and fails if they differ. To fix it, run
`brew services stop redis`, or set `REDIS_PORT` and `REDIS_URL` to another port.
