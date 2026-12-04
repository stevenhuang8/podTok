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
| 12 | Authentication (sign-up, sign-in) | `6441524` | [task-12-auth.md](task-12-auth.md) |
| 13 | Topics and onboarding | `aefa506` | [task-13-topics-onboarding.md](task-13-topics-onboarding.md) |
| 14 | Drive session management | `69c04a5` | [task-14-drive-sessions.md](task-14-drive-sessions.md) |
| 15 | Event logging | `1ccd222` | [task-15-events.md](task-15-events.md) |
| 18 | Keep-going and library | `f7d533f` | [task-18-keep-going-library.md](task-18-keep-going-library.md) |
| 24 | Analytics pipeline (v1 metrics) | `081f804` | [task-24-analytics.md](task-24-analytics.md) |
| 19 | Mobile app setup and navigation | `df47519` | [task-19-mobile-setup.md](task-19-mobile-setup.md) |
| 20 | Mobile onboarding flow | `7d6e204` | [task-20-mobile-onboarding.md](task-20-mobile-onboarding.md) |

## Status of the rest (2026-12-03)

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
- **Now unblocked: task 11 (seed catalog backfill)**, and task 16 (feed ranker) once 13 and
  15 are done (they are). Run `make reindex` after the task 11 backfill.
  16 and 17 need 10; 21 needs 17; 22, 23 and 25 need 21.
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
