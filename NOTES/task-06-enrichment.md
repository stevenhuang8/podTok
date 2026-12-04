# Task 6: Segment enrichment

**Status:** done · **Depends on:** 5

## What was built

`services/ingest/src/podtok_ingest/enrich/`, plus a shared queue helper:

| Module | What |
| --- | --- |
| `enrich/text.py` | Transcript excerpt for a segment, pace (wpm), explicit-language terms, segment embedding |
| `enrich/audio.py` | Loudness (EBU R128) and an audio-quality score from the episode file, via PyAV |
| `enrich/analysis.py` | One Claude call per segment: topics, entities, needs-visuals (with evidence), start/end cut quality; `llm_cache` read-through cache |
| `enrich/worker.py` | Claims segments, downloads each episode's audio once, enriches, stores |
| `jobqueue.py` | `Stage`: the claim / retry / stale-reclaim queue on a status column, now shared by segmentation and enrichment |

- **CLI:** `podtok-ingest enrich [--limit 50] [--loop]`, or `make enrich`.
- **Schema** (migration `acc8baed452a`):
  - new enum `enrichment_status`;
  - `segments.enrich_status`, `enrich_attempts`, `enrich_error`, `enrich_started_at`
    (indexed on status);
  - new table `llm_cache(key, model, response, created_at)`.
- **Settings:** `ENRICHMENT_MODEL` (default `claude-opus-5-5`); uses `ANTHROPIC_API_KEY`.
- **Dependencies:** `av` (PyAV, pinned below 19 for faster-whisper) is now a regular ingest
  dependency rather than only part of the `local-stt` extra.

## What each segment gets

| Column | How |
| --- | --- |
| `topics` | 1–3 slugs from the `topics` table (the 20 onboarding topics), chosen by Claude from an enum in the schema |
| `entities` | Up to 12 `{name, type}`; type is person, organization, place, work, product, event or concept. Deduplicated case-insensitively. |
| `embedding` | Mean of the segment's MiniLM sentence embeddings, L2-normalised (the same model as segmentation) |
| `explicit` | Whole-word match against a list of strong profanity |
| `needs_visuals` | Claude, with a quote as evidence (logged; the feed task should exclude these) |
| `quality_score` | SNR estimate → 0–1, with a clipping penalty |
| `loudness_lufs` | Integrated loudness from FFmpeg's `ebur128` filter over exactly the segment's range |
| `pace_wpm` | Transcript words in the segment ÷ minutes |
| `cut_quality_score` | Mean of Claude's start and end ratings (0–1) |

## Verification

- **36 new tests** (250 Python tests pass in total).
  - **Features (15):**
    - excerpt boundaries, pace;
    - explicit terms, including the mild words and look-alikes that must not match
      ("hell", "Shitake", "Scunthorpe", "Dickens", "retardant");
    - the embedding is unit length;
    - loudness of a known tone (amplitude 0.1 → −23.7 LUFS, matched within 0.6);
    - doubling the amplitude adds 6 dB;
    - only the requested time range is measured (a quiet half and a loud half differ by
      12 dB);
    - clean tone bursts score 1.0, noisy ones under 0.2, clipped audio 0;
    - undecodable files and ranges past the end raise errors;
    - the quality mapping.
  - **Claude analysis (9):** runs the real SDK client with a mocked HTTP layer.
    - The request carries the topic enum, `effort: low` and fallbacks.
    - The prompt includes the text before and after the clip.
    - Cleaning drops unknown or duplicate topics and duplicate or blank entities, and
      clamps ratings to 0–1.
    - The cache prevents a second call.
    - Evidence is kept only when visuals are needed.
    - 429/529 are retryable and 400 is not; refusals and garbled output are handled.
    - The real `llm_cache` table: first write wins.
  - **Worker (7, real Postgres, audio served from a generated WAV file):**
    - every column is filled;
    - one audio download per episode;
    - only pending, unreviewed segments from shows with rights are taken;
    - a 404 on the audio fails that episode's segments;
    - retryable errors are retried 3 times, then fail;
    - undecodable audio fails;
    - a segment with no transcript words fails;
    - explicit and needs-visuals flags are stored.
- **Real end-to-end run against the dev database:**
  - **Setup:** macOS `say` speech about honeybees (27 s), transcribed by faster-whisper
    `tiny`, stored as a temporary episode and segment, with the audio on a local HTTP
    server. Then `podtok-ingest enrich`, using the real MiniLM embedder and one real Claude
    call.
  - **Result:**
    - topics `science, environment`;
    - entities honeybee, queen bee, waggle dance, Varroa mites, foraging;
    - cut quality 0.9;
    - −16.3 LUFS, 189 wpm;
    - quality 0.65 (synthetic speech has almost no pauses, so the noise-floor estimate is
      pessimistic);
    - a 384-dim embedding.
  - The test rows were removed afterwards.
- **Not done:**
  - Spot-checking 20 real segments, as the task asks. No real episodes have been
    processed yet.
  - Timing per segment. Expected: the Claude call takes about 2–3 s and the audio about
    1 s per 10 minutes decoded. The episode download dominates, and it happens once per
    episode.

## Decisions

- **One Claude call per segment instead of three.** The spec has separate prompts for
  topics and entities, needs-visuals, and cut quality. They read the same excerpt, so one
  structured call costs about a third as much and is three times faster. Roughly $0.01
  per segment on `claude-opus-5-5` at `effort: low`; `ENRICHMENT_MODEL` can be changed.
- **Topics are taxonomy slugs; fine detail goes in entities.** `segments.topics` uses the
  same slugs as `user_interests` and `show_topics`, so ranking can match them directly.
  Free-form subjects such as "waggle dance" go in `entities` as type `concept`, so the two
  kinds don't get mixed in one column. The slugs are enforced by an enum in the output
  schema and checked again after parsing.
- **Excerpt sent to Claude:** the first, middle and last 100 words, as the spec says,
  plus 50 words before and after the clip so it can judge whether the cuts are clean.
  The segment title is included too.
- **Cut quality is the mean of the start and end ratings.** The column holds one number.
  The mean keeps both cuts visible; using the minimum would hide a good start behind a
  weak end.
- **Audio through PyAV instead of the ffmpeg command line.** This machine has no ffmpeg.
  PyAV's wheels bundle FFmpeg's libraries, including the `ebur128` filter, so loudness
  uses the reference implementation. Each segment's range is cut exactly with `atrim`
  after a seek, so an hour-long file isn't decoded for every segment.
- **Audio quality is an SNR estimate, not NISQA.** NISQA needs PyTorch and a model
  download. The estimate compares the speech level (95th percentile of 20 ms frames) with
  the noise floor heard in pauses (10th percentile). 10 dB maps to 0 and 40 dB to 1, with
  a penalty for clipping. It catches hiss, room noise, music beds and distortion. It
  underrates speech with almost no pauses (as in the synthetic test). A learned model can
  replace it later behind the same function.
- **Explicit detection uses our own list of strong profanity, not better-profanity.** That
  library also flags mild words, which would mark most conversational shows as explicit.
  Words are matched whole, so mushrooms and place names aren't flagged.
- **LLM response cache in Postgres (`llm_cache`).** The key is a SHA-256 of the prompt
  version, model, system prompt and full prompt. If a segment fails after its Claude call
  (for example, saving fails) and is retried, the cached answer is reused. Changing the
  prompt changes the key automatically.
- **Enrichment is per segment, with its own status columns.** Segments are claimed in
  order of creation and grouped by episode, so a batch downloads each episode's audio
  once. A failed download fails only that episode's segments in the batch (retryable for
  network errors, 408, 429 and 5xx).
- **Refusals fail the segment.** The segmentation check could just drop a segment; here a
  segment without labels shouldn't reach review, so it is marked failed with the reason.
- **Shared `jobqueue.Stage`.** This is the third worker built on the same queue pattern,
  so it is now one helper. Segmentation was moved onto it; its tests still pass.
  Transcription still has its own copy, which can be moved later.
- **For task 7:** auto-approval should require `enrich_status = 'done'` and exclude
  `needs_visuals`. Segments whose enrichment failed should go to human review, not be
  approved.
