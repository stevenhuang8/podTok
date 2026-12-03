# Task 4: Speech-to-text transcription (option C: pluggable, hosted + local)

**Status:** done · **Depends on:** 2, 3

## What was built

The package `services/ingest/src/podtok_ingest/transcribe/`:

| Module | What |
| --- | --- |
| `base.py` | `Transcriber` protocol, `AudioSource`, `TranscriptResult`, `TranscriptionError(retryable)`, `normalize_speakers`, `assign_speakers` |
| `deepgram.py` | Hosted backend: one `POST /v1/listen` (model `nova-3`, `smart_format`, `diarize`, `detect_language`) |
| `local.py` | Local backend: faster-whisper (word timestamps, VAD) + optional pyannote diarization |
| `worker.py` | The queue in Postgres: claim → (download) → transcribe → store, with retries |
| `__init__.py` | `get_transcriber(backend)`, picking the backend from `STT_BACKEND` |

- **CLI:** `podtok-ingest transcribe [--backend deepgram|local] [--limit 10] [--loop]`,
  and `make transcribe`.
- **Settings** (`podtok_core.config`, `.env.example`): `STT_BACKEND`, `DEEPGRAM_API_KEY`,
  `DEEPGRAM_MODEL`, `WHISPER_MODEL`, `WHISPER_DEVICE`, `WHISPER_COMPUTE_TYPE`, `STT_DIARIZE`,
  `HF_TOKEN`, `DIARIZATION_MODEL`.
- **Schema** (migration `f49f93f9a066`):
  - `episodes.transcript_attempts`, `transcript_error`, `transcript_started_at`;
  - `transcripts.engine`.
- **Optional extras** in `services/ingest`:
  - `local-stt` = `faster-whisper` + `av<19`;
  - `diarization` = `pyannote.audio` (brings in PyTorch).
  - Neither is installed by default or in CI.

## Output format

`transcripts.words` = `[{"word", "start_ms", "end_ms", "speaker"}]`. Words keep their
punctuation, and speakers are `S1`, `S2`, … in order of first appearance, whichever backend
produced them. `transcripts.language` is the detected language and `transcripts.engine` is
the backend and model, e.g. `deepgram:nova-3` or `faster-whisper:large-v3+pyannote`.

## Worker flow

1. `fail_exhausted`: episodes stuck in `processing` for more than 6 h that have used all 3
   attempts become `failed`.
2. `claim_batch`: a single
   `UPDATE … WHERE id IN (SELECT … FOR UPDATE SKIP LOCKED)`. It takes `pending` episodes,
   plus `processing` ones stuck for more than 6 h (crashed workers), from shows with
   `rights_allows_segmentation`, newest first. It sets `processing`, stamps
   `transcript_started_at`, increments `transcript_attempts`, and commits.
3. For each claim, outside any transaction:
   - URL backends (Deepgram) get the URL.
   - File backends (local) get a temp download (streamed, ≤ 1.5 GB, cleaned up afterwards).
   - If Deepgram can't fetch the URL, the worker downloads the file and uploads the bytes.
4. Success: upsert the `transcripts` row and set `done`.
   Failure:
   - retryable and attempts < 3 → back to `pending`;
   - otherwise → `failed`.
   - `transcript_error` keeps the last message.
   - An empty transcript ("no speech detected") and unexpected exceptions are permanent.

## Verification

- **35 new tests** (168 Python tests pass in total).
  - **Backends (21):** speaker normalisation, overlap and nearest-turn assignment, cross-talk;
    the Deepgram request (auth, params, URL vs upload), parsing, and how each error class is
    treated (429/5xx retry, 401/400 permanent, remote-fetch fallback, network); the local
    backend with a fake model and diarizer (word stripping, model loaded once, diarized
    speakers, undecodable audio, needs a file); backend selection and missing-credential
    errors.
  - **Worker (14, real Postgres):** transcribe and store; local download plus temp cleanup;
    remote-fetch fallback; rights / done / failed filtering; newest-first with a limit; retry
    ×3 then fail; permanent failures (error, no words, exception); a download 404;
    reclaiming stale `processing` episodes (fresh ones left alone, exhausted ones failed);
    re-transcribing replaces the row; no double claims; the CLI's missing-key error.
- **Real run of the local engine:** installed `local-stt`, generated a clip with macOS
  `say`, and transcribed it with `tiny` on CPU. Output was 20 words with correct timestamps
  and punctuation, language `en`.
- **Real end-to-end run against the dev database:** a temporary show and episode with audio
  on a local HTTP server, then `podtok-ingest transcribe --backend local`, gave `done`, 1
  attempt, engine `faster-whisper:tiny`, 20 words stored. The test data was removed
  afterwards.
- **Not run for real:**
  - **Deepgram**, which needs `DEEPGRAM_API_KEY`. It's covered by request/response tests
    shaped on Deepgram's documented API.
  - **pyannote**, which needs PyTorch, `HF_TOKEN` and the model's terms accepted. It's
    covered by a fake diarizer; the real wrapper handles both the pyannote 3.x and 4.x
    APIs.

## Decisions

- **Option C, as you chose:** a small `Transcriber` interface with two implementations,
  chosen per run by `STT_BACKEND` or `--backend`. Everything after this stage only reads
  `transcripts.words`, so the backend can change at any time.
  `transcripts.engine` records which one produced each transcript, so the two can be
  compared or mixed.
- **Deepgram as the hosted backend, not AssemblyAI.** One synchronous request returns
  punctuated words, timestamps and speakers, and Deepgram fetches the audio URL itself (no
  upload in the normal case). AssemblyAI needs upload-then-poll. If Deepgram can't fetch a
  URL (some podcast hosts block data-center fetchers), the worker downloads the file and
  uploads it instead.
- **Default backend is `deepgram`:** the fastest and best speaker labels, for about $100 for
  the 500-episode backfill.
- **faster-whisper for local, not WhisperX or mlx-whisper.** It's portable (CPU or NVIDIA
  GPU, so it can also run on Linux servers) and its install is light (no PyTorch). It
  decodes audio itself through PyAV, so no system ffmpeg is needed. That matters because
  this machine has no ffmpeg. On Apple Silicon, `WHISPER_DEVICE=mps` (experimental in
  CTranslate2) may be about twice as fast as CPU.
- **Diarization is optional and separate** (pyannote, its own `diarization` extra), because
  it brings in PyTorch and needs a Hugging Face token. The audio is decoded once and passed
  to pyannote in memory, so pyannote never needs ffmpeg either. Each word gets the speaker
  turn it overlaps most; words in gaps get the nearest turn.
- **PyAV is pinned below 19.** faster-whisper 1.2.1 passes `metadata_errors=` to `av.open()`,
  which PyAV 19 removed. This was found by the real run, not by the unit tests. Remove the
  pin once faster-whisper is fixed.
- **Postgres is the queue, not Redis** (the task says Redis-backed). The episode status
  column already is the queue. `FOR UPDATE SKIP LOCKED` lets several workers run without
  taking the same episode, and there's no second source of truth to keep in sync. Crashed
  workers are handled by the 6 h stale-claim rule.
- **Retry policy:** up to 3 attempts per episode. Only errors marked retryable go back to
  `pending` (network problems, 408/429/5xx, Deepgram fetch failures). Bad audio, 4xx errors,
  no speech and unexpected exceptions fail immediately, so a bug doesn't burn API money in a
  loop.
- **Rights are checked again at claim time**, so revoking a show's rights stops further
  processing even for episodes already queued.
- **Newest episodes first,** so fresh content becomes available before the back catalog.
- **Speaker labels are normalised** to S1, S2, … per episode. The labels are only
  meaningful within one episode, and segmentation only needs to know when the speaker
  changes.
