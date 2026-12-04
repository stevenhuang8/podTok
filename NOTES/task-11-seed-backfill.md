# Task 11: Seed catalog: batch backfill 500 episodes from 50 shows

**Status:** in progress. The tooling is built and tested. The backfill itself hasn't run:
it needs the show list (with rights confirmed) and an STT decision. **Intro voice is
decided: local Piper** (the `seed run` default).

## Your to-do list (needed before the backfill can run)

Claude can't do these: they need your decisions, accounts or ears.

### Decisions and setup

- [ ] **Choose the 50 shows and confirm their rights.**
  - Copy `infra/seed/shows.example.toml` to `infra/seed/shows.toml` and add one `[[shows]]`
    per show: `rss_url`, `rights`, `topics`, and optionally `title`, `top_show`, `explicit`.
  - `rights` is required. Say how rights were confirmed: a license tag in the feed, or the
    publisher's permission with its date. Shows without it are refused.
  - Aim for about 20 topics across the list. The slugs are listed in the example file.
- [ ] **Decide how many top shows you can review** (target 10). Mark them
  `top_show = true`. Every segment of a top show waits for a human at `/admin/review`, which
  comes to roughly 80–120 segments per top show at 10 episodes each.
- [ ] **Check the list:**
  `uv run podtok-ingest seed load infra/seed/shows.toml --dry-run`. Fix every problem it
  reports. The warnings (show count, top shows, topics) are advisory.
- [ ] **Choose the speech-to-text engine.** Either:
  - **Deepgram:** about $100 for 500 episodes, fast, the best speaker labels. Put
    `DEEPGRAM_API_KEY` in `.env`.
  - **Local faster-whisper:** free, but hours to days on this Mac. Run
    `uv sync --all-packages --extra local-stt --extra diarization`, set
    `STT_BACKEND=local` and `HF_TOKEN` (for speaker labels), and accept the pyannote model
    terms on Hugging Face.
- [ ] **Set `ANTHROPIC_API_KEY` in `.env`.** It pays for segmentation, enrichment, moderation
  and intro topics: about $100–200 for around 5,000 segments.
- [ ] **Make yourself a reviewer:** `make admin EMAIL=you@example.com`. Your account must
  exist first; sign up through the app or the API.

### Running it

- [ ] **Trial run with one episode per show:**
  `make seed-load` then
  `uv run podtok-ingest seed run --manifest infra/seed/shows.toml --episodes-per-show 1`.
  Check `make seed-status` and listen to a few results before spending on the full run.
- [ ] **Full run:** `make seed-run`. You can stop and restart it at any time; it carries on
  where it left off. To speed up transcription, run `uv run podtok-ingest transcribe --loop`
  in extra terminals and give `seed run` `--stages segment,enrich,moderate,intros,publish`.
- [ ] **Review** top-show and flagged segments at `/admin/review`. Then run
  `uv run podtok-ingest seed run --manifest infra/seed/shows.toml --stages intros,publish`
  so the newly approved segments get intros and audio.
- [ ] **Handle failures:** `make seed-status` lists the commonest errors per stage. Fix the
  cause (a key, a quota, a dead feed), then `uv run podtok-ingest seed retry STAGE`.

### Finishing

- [ ] **Rebuild the search index:** `make reindex`.
- [ ] **Confirm the targets:** `make seed-status` should show 3,000+ servable segments.
- [ ] **Spot-check 10 random segments by ear:** the intro, the cut points, and the loudness.
- [ ] **Tell Claude** when it's done. Claude will re-check ANN recall on the real embeddings
  (task 10) and mark task 11 done.

## What was built

| Where | What |
| --- | --- |
| Migration `5a1e7c3d9b20` | `transcript_status` gets `skipped` (a back-catalog episode left out of the pipeline); `shows.rights_note` (how rights were confirmed) |
| `podtok_ingest/rss.py` | **Back-catalog cap:** the first poll that stores episodes for a show queues only the newest `RSS_BACKLOG_EPISODES` (default 10); the rest are stored as `skipped`. Later polls queue every new episode. |
| `podtok_ingest/seed.py` | Manifest parsing and checks, `load_shows`, `cap_episodes`, progress (`collect_status`, `show_progress`, `failure_groups`), `retry_failed`, and the `drive` loop |
| `podtok_ingest/cli.py` | `podtok-ingest seed load / cap / run / status / retry` |
| `infra/seed/shows.example.toml` | Manifest format, with two placeholder shows (not real ones) |
| `Makefile` | `make seed-load`, `make seed-run`, `make seed-status` (`SEED=infra/seed/shows.toml` by default) |

### Why the back-catalog cap was needed (affects more than the seed)

RSS polling used to store every episode in a feed as `pending`, and transcription takes
pending episodes newest first across all shows. So adding one show with a 600-episode
feed queued all 600 for transcription (about $120 on Deepgram) and the rest of the
pipeline. With 50 shows that is tens of thousands of episodes instead of 500. The cap is
in `rss.py`, so it also applies to `shows add` + `rss poll` outside the seed.
"First poll" means *the show has no episodes yet*, not `last_fetched_at is null`, because
a failed first fetch also sets `last_fetched_at`.

### The manifest

TOML, one `[[shows]]` per show: `rss_url`, `rights`, `topics` (slugs from the 20 onboarding
topics), and optionally `title`, `top_show`, `explicit`.

- **`rights` is required.** It is free text saying how rights were confirmed, and is
  stored in `shows.rights_note` for audits.
- **Validation is all or nothing:** every problem is reported, and nothing is loaded if
  any entry is invalid. Unknown topic slugs are checked against the database before
  anything is written.
- **Warnings, not errors,** when the list departs from the targets (50 shows, 10 top shows,
  about 20 topics). A smaller trial run is fine.
- **Loading** sets `rights_allows_segmentation`. `show_topics` becomes exactly the
  manifest's topics. It never clears an explicit flag that came from the feed. The title
  given is a placeholder until the first poll.

### Episode choice (`cap_episodes`)

Each show gets its newest `--episodes-per-show` (default 10) episodes, leaving out ones
known to be shorter than `--min-minutes` (default 10; trailers and bonus clips yield no
segments). It runs after the poll in `seed run`, and on its own as `seed cap`.

- **Work under way counts toward the cap:** episodes processing, done, or pending a retry.
  They are never touched.
- **Failed episodes don't count,** so the next-newest one replaces them.
- **It only moves untouched episodes** (pending with no attempts, or skipped) between
  pending and skipped.
- **It is idempotent.** Raising the cap later brings skipped episodes back.
- **Shows that can't reach the cap** (short feeds, all short episodes) are counted and
  reported.

### Driving the pipeline (`seed run`)

`seed run` polls RSS, applies the cap, then repeats passes over the stages, one batch of
each stage per pass, in pipeline order: transcribe, segment, enrich, moderate, intros,
publish.

- **Why one batch per pass:** segments flow down the pipeline while transcription is
  still going, instead of waiting for all 500 transcripts.
- **When it stops:** after a pass where no stage had anything to do.
- **When everything is retrying:** a pass where no row succeeded waits `--idle-sleep`
  (30 s) before the next.
- **Progress:** printed every `--report-every` passes, and with the commonest errors at
  the end.
- **It reuses the existing workers' `run_batch` functions as they are.** All the retry,
  backoff and stuck-row handling of tasks 4–9 still applies: rows stuck in `processing`
  past a stage's `stale_after` are claimed again, or failed once their attempts run out.
- **Backends are built before any work starts,** so a missing key fails at once. With no
  key, the default (Deepgram) STT stops with `DEEPGRAM_API_KEY is not set`.

**Parallel workers:** transcription is the slow stage. Run `podtok-ingest transcribe --loop`
in several terminals (they share the Postgres queue with `SKIP LOCKED`). Give `seed run`
`--stages segment,enrich,moderate,intros,publish` so it doesn't transcribe too.

**Human review:** segments sent to review (all of a top show's, plus flagged ones) wait
at `/admin/review`. `seed run` doesn't wait for them. Once reviewers approve some, run
`seed run --stages intros,publish` again.

### Monitoring and failures

- **`seed status [--manifest] [--by-show] [--failures]`** shows:
  - shows, including feed errors and shows never polled;
  - episodes queued against the 500 target, and how many were skipped;
  - each stage's pending, processing, done and failed counts, with **STUCK** for rows
    processing past `stale_after`;
  - the review outcome (approved, rejected, awaiting a human);
  - servable segments (approved, with audio and intro) against the 3,000 target, by pool;
  - one line per show (`--by-show`);
  - the commonest error messages per stage (`--failures`).
- **`seed retry STAGE`** puts a stage's failed rows back to pending and resets their
  attempts. The scope is the manifest's shows, or every rights-cleared show. Use it after
  fixing the cause, e.g. a key or quota.

## Verification

- **22 new tests** (380 Python tests pass in total):
  - manifest parsing, every validation error, and the example file;
  - warnings;
  - CLI refusal of a bad manifest;
  - loading (new shows, updates, topic replacement, explicit kept, unknown topics rejected
    before writing);
  - the cap (newest and long enough, idempotent, raising it, work under way, failed ones
    replaced, other shows untouched);
  - status counts and rendering, including stuck and scope;
  - per-show progress, failure groups, retry (episode and segment stages, scope);
  - driver passes, the idle sleep and the max-passes limit;
  - the RSS first-poll cap, including after a failed first fetch.
- **Smoke test on the dev database:**
  - `make migrate` applied the migration;
  - `seed load infra/seed/shows.example.toml --dry-run` validated it and showed the
    warnings;
  - `seed status` rendered;
  - `seed run` built every backend (Piper included) and stopped with a clear error when
    there was no STT key or no shows.
- **Not yet done:** a real run. Nothing has been fetched, transcribed or spent. The driver
  hasn't run against real stages end to end.
