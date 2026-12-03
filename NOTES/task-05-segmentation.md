# Task 5: Topic-shift segmentation with context and mid-sentence checks

**Status:** done · **Depends on:** 4

## What was built

`services/ingest/src/podtok_ingest/segment/`, plus a shared embedder:

| Module | What |
| --- | --- |
| `embeddings.py` | `Embedder` protocol; `FastEmbedder` runs all-MiniLM-L6-v2 (384-dim) through fastembed. Task 6 reuses it for `segments.embedding`. |
| `segment/sentences.py` | Rebuilds sentences from transcript words; marks which ones are clean sentence starts |
| `segment/boundaries.py` | Window similarity → depth score per sentence boundary → `choose_cuts` (dynamic programming over 3–15 min segments) |
| `segment/context.py` | The context-dependence check and title: `ClaudeContextChecker` (structured output) and `HeuristicContextChecker` (phrase list) |
| `segment/pipeline.py` | `segment_words(words, embedder, checker)`: transcript → segment drafts and rejections. No database access. |
| `segment/worker.py` | Postgres queue (same design as transcription): claim, segment, store, retry |

- **CLI:**
  - `podtok-ingest segment [--checker claude|heuristic] [--limit] [--loop] [--episode ID]`
  - `--episode ID --dry-run` prints the kept and rejected segments for one episode without
    saving anything, for tuning and spot checks.
  - Also available as `make segment`.
- **Schema** (migration `1d289bfc0d6c`):
  - new enum `segmentation_status`;
  - new columns `episodes.segment_status`, `segment_attempts`, `segment_error`,
    `segment_started_at`, indexed on status.
- **Settings:**
  - `SEGMENTATION_MODEL` (default `claude-opus-5-5`);
  - `EMBEDDING_MODEL` (default `sentence-transformers/all-MiniLM-L6-v2`);
  - it uses the existing `ANTHROPIC_API_KEY`.
- **New ingest dependencies:** `anthropic` 2.17, `fastembed`, `numpy`. There's no PyTorch.

## How a transcript becomes segments

1. **Sentences.**
   - Words are grouped into sentences at terminal punctuation, ignoring common
     abbreviations ("Dr.", "e.g."). A change of speaker also starts a new sentence.
   - A stretch longer than 60 words with no punctuation is broken at the next pause over
     500 ms. That break is marked *not a clean start*, so a segment can never begin there.
2. **Similarity across each boundary.** Every sentence start is a possible boundary. Its
   similarity is the cosine between the mean embedding of the 30 s of speech before it and
   the 30 s after it.
3. **Boundary score.** A TextTiling depth score (how far similarity dips below the nearest
   peaks within 60 s on each side), plus up to 0.15 for a pause of up to 2 s.
4. **Choosing cuts** (dynamic programming over clean sentence starts):
   - Each kept segment is 3–15 minutes.
   - The objective is the sum of segment start scores, minus 0.3 per segment, minus a
     log-length penalty around 6 minutes.
   - Audio that can't fit a valid segment (a 2-minute episode, a 1-minute tail) is left
     out, at a cost per minute so it's only dropped when it has to be.
5. **Context check, one call per candidate segment.**
   - **What Claude sees:** the two sentences before the cut (marked as unheard), the first
     three sentences numbered with the ones a clip may start at, and a 250-word preview.
   - **What it returns:** the earliest sentence the clip can start at, or `null`, plus a
     reason and a title of at most 60 characters.
   - **Moving the start:** if it says start at sentence 2, the start moves there (often
     rescuing the segment). If that leaves under 3 minutes, the segment is rejected.
   - **`null`:** rejects the segment.
6. **Store.** Replace the episode's segments with the accepted ones (`review_status =
   'pending'`, title set) and set `segment_status = done`. An episode with zero segments
   is still `done`, so it isn't picked up again.

## Verification

- **51 new tests** (219 Python tests pass in total). They use a synthetic transcript
  generator, which creates topic blocks with exact timings, and a fake embedder with one
  direction per topic.
  - **Algorithm (20):** sentence splitting, abbreviations, speaker changes, unpunctuated
    runs; cuts land on the planted topic shifts (5 topics → 5 segments, starts within about
    two sentences); a 60-minute, 10-topic episode gives 8–12 segments; a single-topic
    40-minute episode is split into valid lengths; a 22-minute topic is split; a
    2.5-minute episode gives no segments; a short tail is merged or dropped; no cut lands
    on a non-clean start; empty input.
  - **Context check (19):** runs the real Anthropic SDK client with a mocked HTTP layer.
    It checks the request (model, JSON schema, `effort: low`, the fallback beta header and
    `fallbacks: "default"`) and the prompt contents; parsing; a disallowed start index
    moves to the next allowed one; `null` and refusals reject; long titles are trimmed;
    429/529/500 are retryable and 400/401 are not; garbled output; the phrase-list cases.
  - **Pipeline and worker (12, real Postgres):** titled segments, each with 3 opening
    sentences and the sentences before it; moved starts, rejections and fallback titles;
    rejection when moving the start leaves too little; short episodes make no model
    calls; stored rows; only transcribed episodes from shows with rights are taken; zero
    segments still counts as done; retries ×3 then fail; unexpected errors fail
    immediately; stale claims are reclaimed; a re-run replaces the segments; `--episode`.
- **Real embedding model:** MiniLM through fastembed (a 12 s first download, then about
  0.1 s for 50 sentences) on hand-written text covering five topics, with segment lengths
  scaled down. Cuts landed exactly on all four topic shifts. The result was the same with
  no pauses between topics, so it comes from the embeddings, not the silence.
- **Real Claude calls (2):**
  - An opening that starts "And that's exactly why…" after a bridge collapse moved to
    sentence 2, titled "Why long suspension bridges are tested in wind tunnels".
  - A self-contained opening about honeybees was kept at sentence 0.
  - Each call took 2–3 s.
- **Not done yet:**
  - The task's manual review of 20 segment starts from 10 real episodes. No real
    episodes are transcribed yet (that needs `DEEPGRAM_API_KEY` or the local engine on
    real feeds). Use `segment --episode … --dry-run` for it.
  - Timing per real hour-long episode. Expected: embeddings of about 2 s plus 10–15
    Claude calls of 2–3 s each, so about 30–45 s, well under the 5-minute target.

## Decisions

- **fastembed instead of sentence-transformers.** It runs the same all-MiniLM-L6-v2 model
  (384-dim, matching `segments.embedding`) on ONNX Runtime, so the ingest service doesn't
  need PyTorch (hundreds of MB). The model downloads about 90 MB on first use. The CLI
  loads it before claiming any episode, so a download failure stops the command instead of
  failing episodes.
- **Relative depth scores instead of a fixed "similarity < 0.7" threshold.** With MiniLM,
  similarity within a single topic was only about 0.43 on the test text, so a 0.7
  threshold would call nearly every sentence a topic shift. The right level also changes
  with speaking style. Depth scores measure each dip against its own neighbourhood.
- **Pauses count as a bonus, not a requirement.** The spec asks for "similarity below the
  threshold *and* a pause over 2 s". Conversational podcasts rarely pause for 2 s at a
  topic change, so requiring it would find almost no cuts.
- **Cuts are chosen with dynamic programming, not greedily.** The length limits (3–15
  minutes) and boundary quality are optimised together. A greedy pass can paint itself
  into a corner, for example leaving a 2-minute remainder. Target length: 6 minutes, which
  gives 8–12 segments per hour.
- **Mid-sentence cuts are prevented, not just rejected.** Cuts can only land on clean
  sentence starts; the explicit check before the Claude call is only a safety net. Breaks
  forced at a pause in unpunctuated text are never clean.
- **One Claude call per candidate, which also writes the title.** Combining the
  context check and the title halves the number of calls. The model can also move the
  start forward by up to two sentences instead of only answering yes or no, which saves
  segments that open with a back-reference ("And that's why…").
- **Model `claude-opus-5-5`** at `effort: low`, with structured JSON output.
  - **Fallbacks:** server-side fallbacks (`fallbacks: "default"`) are on, so a policy
    decline is retried on a fallback model. A refusal that remains rejects that segment
    instead of failing the episode.
  - **Cost:** roughly $0.01 per call, about $0.10–0.15 per hour-long episode.
  - **Cheaper option:** `SEGMENTATION_MODEL` can be changed to a cheaper model (for
    example `claude-haiku-5-5`, about 40× cheaper) if it holds up on real openings. That's
    your call.
  - **Batch API:** it would halve the cost, but results can take hours. Not used, because
    segments should be ready soon after transcription.
- **Fallback without a key:** a phrase-list check ("as I said", "going back to", openings
  like "That…" or "They…"), with the first sentence as the title. The CLI logs a warning
  when it uses it. It's cruder, but the pipeline still runs.
- **Segmentation status columns on `episodes`, instead of the spec's
  `NOT EXISTS (segments)`.** An episode that legitimately has no segments (under 3
  minutes, or every candidate rejected) would otherwise be picked up again forever. This
  also gives retries, error messages and crash recovery, the same as transcription (3
  attempts, reclaimed after 1 h stuck).
- **Rejected candidates are logged, not stored.** The segments table only holds segments
  that are actually offered for review; the log and `--dry-run` show what was dropped and
  why.
- **Task 6 owns embeddings and cut quality.** Segmentation writes the boundaries and
  titles only. `segments.embedding` and `cut_quality_score` are left empty, but the same
  embedder is ready for task 6.
- **Known gap:** if an episode is transcribed again, its segments aren't redone
  automatically. Set `segment_status` back to `pending` to redo them.
