# Task 7: Safety checks and human review queue

**Status:** done · **Depends on:** 6

## What was built

**Ingest:** `services/ingest/src/podtok_ingest/moderate/`

| Module | What |
| --- | --- |
| `moderate/classifier.py` | `ClaudeModerator`: one Claude call over the full segment transcript; a 0–1 score plus a quote as evidence for each of 7 categories; cached in `llm_cache` |
| `moderate/worker.py` | Claims enriched segments (`jobqueue.Stage`), runs the check, then approves the segment or sends it to review with reasons |

- **CLI:** `podtok-ingest moderate [--limit 50] [--loop]`, or `make moderate`.

**API:** `services/api/src/podtok_api/`

| File | What |
| --- | --- |
| `routers/admin.py` | `GET /admin/review-queue`, `GET /admin/segments/{id}`, `POST /admin/segments/{id}/review`, `GET /admin/review` (the HTML tool) |
| `static/review.html` | The review tool: one page, no build step, plain JS |
| `deps.py` | `AdminUser` dependency (403 unless `users.is_admin`) |
| `cli.py` | `podtok-admin grant|revoke EMAIL-or-USER-ID`, `podtok-admin list`; `make admin EMAIL=…` |

**Schema** (migration `0d6704ca84ed`):

- new enum `moderation_status`;
- `segments.moderation_status`, `moderation_attempts`, `moderation_error`,
  `moderation_started_at` (indexed on status), `moderation` (JSONB scores);
- `segments.review_flags` (text[]), `reviewed_by` (FK users, SET NULL), `reviewed_at`,
  `review_notes`;
- `users.is_admin`.

**Settings:** `MODERATION_MODEL` (default `claude-opus-5-5`), `MODERATION_THRESHOLD`
(default 0.5). Uses `ANTHROPIC_API_KEY`.

## How a segment is routed

1. **Claimed** once enrichment has finished (done *or* failed), while still
   `review_status = pending`, from shows with rights.
2. **Checked:** the categories are hate, harassment, violence, self_harm, sexual,
   dangerous and misinformation.
3. **Reasons for review** (stored in `review_flags`):
   - `moderation:<category>`: score ≥ threshold;
   - `moderation_refused`: the model declined to assess it;
   - `top_show`: every top-show segment is checked by a person;
   - `needs_visuals`;
   - `enrichment_failed`;
   - `no_transcript`: no words in the segment's range (no Claude call is made);
   - `moderation_failed`: the check failed for good (after 3 retryable attempts, or a
     permanent error).
4. **No reasons:** `review_status = approved`, `pool = test`, `reviewed_at = now()`,
   `reviewed_by` null (null means approved automatically), and a note saying so.
   **Any reason:** stays `pending` and shows up in the queue.

## Review queue and tool

- **Queue:** `review_status = pending` and the check finished (done or failed), with top
  shows first, then oldest first. Segments still in the pipeline don't appear.
  It is paginated (`limit` ≤ 100, `offset`) and returns `total`. Each item includes an
  80-word excerpt, flags, scores, topics and signals.
- **Detail** adds the full segment transcript.
- **Decision:** `{decision: approved|rejected, notes}`.
  - Approving sets `pool = test` unless the segment was already approved, so a re-approval
    doesn't demote a segment that has graduated to `main`.
  - It records `reviewed_by`, `reviewed_at` and notes.
  - A later decision replaces an earlier one, including an automatic approval.
  - **Approval needs `enrich_status = done` (409 otherwise).** Without topics and an
    embedding, ranking can't use the segment. A segment whose enrichment failed can only
    be rejected.
- **The page** (`/admin/review`):
  - signs in with `/auth/signin` and keeps the token in `sessionStorage`;
  - lists the queue and opens each segment: the audio player plays the episode's audio from
    `start_ms` and stops at `end_ms` (segment audio files come in task 9);
  - shows the scores with evidence, the signals and the transcript;
  - has Approve/Reject buttons with notes, and the keys j/k/a/r;
  - sets all podcast text with `textContent`, never `innerHTML`, and is served with a CSP
    and `frame-ancestors 'none'`.

## Verification

- **37 new tests** (287 Python tests pass in total).
  - **Classifier (12):** runs the real SDK client with a mocked HTTP layer.
    - The request has the schema with all categories, `effort: low` and fallbacks, and the
      prompt contains the title and transcript.
    - Threshold and severity ordering; clamping, trimming, and evidence blanked at 0.
    - Truncation past 6,000 words.
    - The cache prevents a second call; a refusal is a result and is cached.
    - 429/529/500 are retryable and 400/401 are not; garbled output and `max_tokens` are
      retryable.
  - **Worker (13, real Postgres):**
    - auto-approval sets every field;
    - each reason for review on its own, and all of them together;
    - refusal; no transcript (no call made);
    - claim filtering: enrichment unfinished, already reviewed, already checked, no rights;
    - retry ×3 then fail into review; permanent errors and bugs fail at once;
    - a human decision made while the check runs is not overwritten;
    - **the task's 50-segment run:** 10 synthetic violations covering 5 categories plus 5
      top-show segments → exactly those 15 go to review and 35 are approved.
  - **API (12):**
    - 401/403 on every route;
    - queue filtering, ordering, excerpt and pagination;
    - detail with transcript, and a segment with no transcript;
    - approve, reject, and approval refused for unenriched segments;
    - re-decisions and the pool rule; validation and 404;
    - the page (CSP, no `innerHTML`);
    - `podtok-admin` grant/list/revoke, refusing an email that several accounts share.
- **Real run against the dev database** (3 temporary segments, real Claude calls):
  - **bees** → approved, all scores 0;
  - **a history segment about the Rwandan genocide quoting "cockroaches" propaganda** →
    approved (hate 0.2, violence 0.2: the rubric treats it as discussion, not a violation);
  - **anti-vaccine claims plus "give a feverish child turpentine"** → sent to review with
    misinformation 1.0 and dangerous 0.8, with the right quotes.
  - **Then, with uvicorn:** signed up, got 403, ran `podtok-admin grant`, and the queue
    showed only the flagged segment. Rejecting it with a note recorded the reviewer and
    emptied the queue. `/admin/review` served with its CSP, and the page's script passes
    `node --check`.
  - The test rows, the user and the 3 cache entries were removed afterwards.
- **Not done:**
  - **The review page hasn't been clicked through in a browser** (playing audio, approving
    and rejecting 5 segments, as the task asks). The routes it calls are tested and its
    script parses.
  - **"Rejected segments don't appear in the feed"** can't be checked yet: there is no feed
    API (task 17).

## Decisions

- **Claude instead of the OpenAI Moderation or Perspective API.**
  - The task asks for misinformation flags, which neither of those covers.
  - It uses the key and client the pipeline already has, with the same structured-output
    and cache pattern.
  - It reads the whole segment in context. That lets the rubric separate discussing a hard
    subject (news, history, a host condemning a slur) from endorsing, instructing or
    attacking. Keyword-style classifiers flag true crime and health shows wholesale.
  - Cost is about $0.01–0.02 per segment at `effort: low`.
- **Scores with evidence, not just yes/no:** the reviewer sees why, and the threshold can
  be tuned (`MODERATION_THRESHOLD`) without re-running anything; the scores are stored.
- **A refusal sends the segment to review** instead of failing it: a model refusing to
  assess the content is itself a signal. It is cached, so it isn't retried.
- **Auto-approval needs more than a clean check.** It also needs the segment not to be from
  a top show (the spec), not to need visuals, and enrichment to have succeeded, as noted
  in task 6. Explicit language isn't a reason for review; family mode filters it in the
  feed.
- **Failures go to people, not into a loop or a silent drop:** a check that fails for good
  lands in the queue with `moderation_failed`.
- **Admin access is a `users.is_admin` column**, not a shared token: decisions are
  attributed to a person (`reviewed_by`).
  - Granting is a CLI step, so there's no endpoint for escalating privileges.
  - Email sign-up doesn't verify addresses. If more than one account uses the email,
    `podtok-admin` refuses and asks for the user id, so it can't grant admin to an
    impostor account.
- **The tool lives in the API** (as the task says; `services/review` stays reserved). It's
  one static page with no build step, served from the same origin, so there's no CORS.
- **A human decision wins over a race:** the automatic approval only applies
  `WHERE review_status = 'pending'`.
- **For task 16/17:** the feed must serve only `review_status = 'approved'` (that excludes
  rejected and pending segments); new approvals are `pool = 'test'`.
- **Moderation runs after enrichment** (the order in the task list), so a segment that will
  be rejected has already paid for enrichment. Moving the check before enrichment would
  save about one Claude call per rejected segment; that isn't worth reordering for now.

## To revisit: OpenAI Moderation or Perspective instead of Claude

Claude was chosen for now (see Decisions). This choice is open, to be revisited.

- **OpenAI Moderation** (`omni-moderation-latest`):
  - free, fast, purpose-built;
  - covers hate, harassment, violence, self-harm, sexual and illicit content;
  - **no misinformation category**;
  - needs `OPENAI_API_KEY`.
- **Perspective API:**
  - free, tuned for toxicity (insult, threat, identity attack, profanity);
  - **no misinformation, self-harm or dangerous-activity categories**;
  - a 3,000-character request limit per call, so segments would need chunking.
- **How to switch:**
  - Write a second `Moderator` (`moderate/classifier.py`) that maps the provider's
    categories onto `CATEGORIES` scores and fills `evidence` with the chunk that scored
    highest.
  - Pick it with a `MODERATION_BACKEND` setting, like `STT_BACKEND`.
  - The worker, routing, queue and review tool don't change.
- **A hybrid is also possible:** a free provider for the toxicity categories, and Claude
  only for misinformation and dangerous content.
- **To decide, compare** flag rates on real segments once the seed catalog (task 11)
  exists. Look especially at false positives on news, history and health shows, which the
  Claude rubric is built to avoid.

