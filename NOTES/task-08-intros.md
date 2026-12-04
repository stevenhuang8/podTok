# Task 8: Spoken intro scripts and TTS

**Status:** done · **Depends on:** 7

## What was built

`services/ingest/src/podtok_ingest/intro/`, plus object storage:

| Module | What |
| --- | --- |
| `intro/script.py` | The intro text: speakable show name, Claude's topic phrase (`ClaudeTopicWriter`; `TitleTopicWriter` without a key), "N minutes", and the normal / strict / minimal levels |
| `intro/tts.py` | `OpenAISynthesizer` (raw PCM from the speech API) and `PiperSynthesizer` (local), silence trimming, Ogg Opus encoding with PyAV |
| `intro/worker.py` | Claims approved segments without an intro, enforces the length limit, uploads by content hash, stores the result |
| `storage.py` | `S3Store` (boto3; SeaweedFS locally) and an in-memory store for tests. Task 9 can reuse it. |

- **CLI:** `podtok-ingest intros [--backend openai|piper] [--limit 20] [--loop]`, or
  `make intros`.
- **Schema** (migration `1eaa029e286e`):
  - new enum `intro_status`;
  - `segments.intro_status`, `intro_attempts`, `intro_error`, `intro_started_at`
    (indexed on status);
  - `segments.intro_duration_ms`.
  - `intro_text` and `intro_audio_url` already existed.
- **Settings:**
  - `TTS_BACKEND` (`openai` by default, or `piper`);
  - `OPENAI_API_KEY`, `OPENAI_TTS_MODEL` (`gpt-4o-mini-tts`), `OPENAI_TTS_VOICE`
    (`alloy`);
  - `PIPER_VOICE` (`en_US-lessac-medium`), `PIPER_DATA_DIR` (`~/.cache/podtok/piper`);
  - `INTRO_MODEL` (`claude-opus-5-5`), `INTRO_MAX_MS` (7000).
- **Dependencies:**
  - `boto3` and `openai` are regular ingest dependencies.
  - `piper-tts` is in a new `local-tts` extra: `uv sync --all-packages --extra local-tts`.
  - Note that a plain `uv sync --all-packages` *removes* installed extras (that happened
    once during task 7). Pass `--extra local-stt --extra local-tts` to keep them.

## How an intro is made

1. **Script:** `"<show>: <topic>, <N> minutes."`.
   - **Show name:** made speakable by dropping taglines after `:` / `|` / ` - `, bracketed
     parts, emoji, host credits ("… with Guy Raz", only if two or more words remain, so
     "Conversations with Tyler" stays whole) and a trailing "Podcast". "Vs" becomes
     "versus". It is capped at 6 words.
   - **Topic:** written by Claude from the title, topics and entities. It is asked for at
     most 6 words and cut only beyond 8.
   - **N:** the rounded minutes, at least 1, with "1 minute" singular.
2. **Speech:** synthesize, then trim leading and trailing silence (−40 dB below the peak,
   keeping 80 ms of padding), so the stored length is what the listener hears.
3. **Length limit:** if the intro is over `INTRO_MAX_MS`, write it again: strict (a 3-word
   topic), then minimal (`"<show>, N minutes."`). If even that is too long, the segment
   fails.
4. **Encode** Ogg Opus, 48 kHz mono, 32 kbps (about 18 KB for 4.5 s). Upload to
   `intros/<sha256(engine:model:voice, text)>.opus` with the duration in the object's
   metadata, `Content-Type: audio/ogg; codecs=opus`, and an immutable cache header.
5. **Store** `intro_text`, `intro_audio_url` and `intro_duration_ms`.

## Verification

- **50 new tests** (337 Python tests pass in total).
  - **Script (27):**
    - show-name cleanup, 13 real-world shapes, including `99%`, emoji, "with" credits
      and the names that must keep "with";
    - minutes rounding; tidying; levels; the title fallback;
    - the Claude request (word limit in the prompt, entities, `effort: low`) and its cache
      key per level;
    - word slack; errors (429 retryable; 400, refusal and empty topic not; garbled output
      retryable).
  - **TTS (13):**
    - trimming;
    - Opus round trip at 22.05, 24 and 48 kHz (decoded length within 25 ms, about
      32 kbps);
    - the OpenAI request body (model, voice, `pcm`, instructions) and PCM parsing, with
      the real SDK and mocked HTTP;
    - OpenAI error classes and empty audio;
    - **real Piper** speaking apostrophes, `&`, `%`, years and "30mm" (skipped if the
      voice isn't downloaded).
  - **Worker (10, real Postgres):**
    - every field is stored and the stored file's decoded length matches;
    - claim filtering;
    - strict and minimal rewrites; failing when even minimal is too long;
    - cache sharing, and a different voice never reuses another voice's audio;
    - a refusal falls back to minimal;
    - retryable writer, TTS and storage errors retry 3 times; permanent errors and bugs
      fail at once;
    - silent audio is rejected;
    - 20 segments.
- **Real run:**
  - **Setup:** 10 approved segments with realistic show names, real Claude topics, the
    Piper voice, uploaded to the local SeaweedFS.
  - **Each file was then downloaded from its public URL** (200,
    `audio/ogg; codecs=opus`) and transcribed with faster-whisper to check what is
    actually said.
  - **Result:** all 10 between 3.7 and 5.8 s, about 1.7–2.0 s to make each (target
    < 10 s). The speech matches the scripts, including "99%", "1453", "1990s", "2025",
    "Bob's Burgers and Fries".
  - **The first pass found three problems, all fixed and re-run:**
    - "How I Built This with Guy" (the 6-word cap) → host credits are dropped;
    - Claude turned "in 2025" into "this year" → the prompt now forbids relative dates;
    - a 7-word topic lost its last word → 2 words of slack.
  - **Listening checks:**
    - "Science Vs" was spoken "V S" → now "versus".
    - One "13 minutes" sounded like "10" to whisper `base`, but `small` heard "13"
      correctly, so it was the checker, not the voice.
  - Unchanged scripts were served from the cache on the re-run (no new synthesis).
  - The test rows, the 17 uploaded files and the cache entries were removed afterwards.
- **Not done:**
  - **OpenAI TTS hasn't been run for real:** `OPENAI_API_KEY` isn't set on this machine.
    It's covered by request and response tests on the real SDK. To try it, set the key and
    run `make intros`.
  - **Nobody has listened to the intros by ear;** whisper transcription stood in for that.
    Listen to a few before launch, especially with the OpenAI voice.

## Decisions

- **OpenAI TTS with Piper as the local option** (your choice), switched by `TTS_BACKEND`
  like `STT_BACKEND`.
  - **OpenAI:** `gpt-4o-mini-tts` costs about $0.0003 per intro and takes steering
    `instructions` ("calm radio announcer").
  - **Piper:** free, offline, and about 0.5–2 s per intro on CPU. It replaces Coqui, which
    the spec mentions but which is no longer maintained.
- **Claude writes only the topic.** Code assembles show and minutes, so the format and the
  numbers can never be wrong, and a refusal or rejected request can fall back to
  "Show, N minutes." instead of leaving a segment without an intro.
- **Audio files are named by content hash, not `intros/{segment_id}.opus` as the spec
  says.** That makes "cache TTS for identical scripts" free (a HEAD on the hash before
  synthesizing) and lets identical intros share one file. The engine and voice are in the
  hash, so changing voice regenerates everything. The duration lives in object metadata,
  so a cache hit needs no decoding.
- **The length is measured after trimming silence,** from the samples, so it's exact and
  matches what plays. Up to 7 s is accepted; the 3–5 s target isn't enforced, because long
  show names push some intros to about 5.8 s.
- **Ogg Opus at 32 kbps, encoded with PyAV.** There's no system ffmpeg; PyAV's bundled
  libopus works. iOS 17+ and Android play Ogg Opus. If the mobile player (task 21) has
  trouble, switch `encode_opus` to AAC/M4A in one place.
- **Claim order:** segments are taken in the order they were reviewed, so newly approved
  segments get intros first.
- **`intro_text` stores the spoken form** (for example "Science versus"), which is also
  what the app should show as a caption.
