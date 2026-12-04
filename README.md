# pod_tok

A hands-free, audio-only feed for the car: short spoken segments, one after another, ranked
for the listener and steered with steering-wheel buttons and voice. Product spec:
[`.taskmaster/docs/prd.md`](.taskmaster/docs/prd.md).

## Layout

| Path | What |
| --- | --- |
| `apps/mobile` | React Native app (phone UI, CarPlay, Android Auto) |
| `packages/core` | `podtok_core`: shared settings and utilities for the Python services |
| `services/api` | `podtok_api`: FastAPI backend (auth, onboarding, sessions, feed, events, library, admin) |
| `services/ingest` | `podtok_ingest`: ingestion workers (RSS → transcribe → segment → enrich → review → intro → publish) |
| `services/ranking` | `podtok_ranking`: retrieval, scoring and rerank rules |
| `services/analytics` | `podtok_analytics`: daily v1 success metrics (`podtok-analytics compute` / `report`) |
| `services/review` | Reserved; review tool lives in the API's admin routes for now |
| `infra` | `docker-compose.yml` for Postgres 16 + pgvector, Redis and SeaweedFS (S3-compatible) |

## Prerequisites

- Docker
- [uv](https://docs.astral.sh/uv/) (Python 3.12+ is installed by uv if needed)
- Node 20+ (for the mobile app and Task Master)

## Setup

```bash
cp .env.example .env      # then fill in API keys you have
make up                   # start Postgres, Redis, S3 storage (waits for health checks)
make check-infra          # verify pgvector, Redis and S3 storage
make sync                 # install all Python packages into .venv
make migrate              # create/upgrade the database schema
make test                 # run every Python test suite
make api                  # API on http://localhost:8000 (GET /health)
```

Local services:

| Service | URL | Credentials |
| --- | --- | --- |
| Postgres | `localhost:5432`, db `podtok` | `podtok` / `podtok` |
| Redis | `localhost:6379` | none |
| S3 API (SeaweedFS) | `http://localhost:9000`, bucket `podtok-audio` (anonymous read) | `podtok` / `podtok-secret` |
| SeaweedFS filer UI | `http://localhost:8888` | none |
| Grafana (metrics dashboard) | `http://localhost:3000` | anonymous viewer; `admin` / `admin` |

Override host ports with `POSTGRES_PORT`, `REDIS_PORT`, `S3_PORT`, `S3_FILER_UI_PORT` and `GRAFANA_PORT`
if they clash with something already running. `make reset-infra` deletes all local data.

MinIO is not used because it no longer publishes free Docker images; any S3-compatible
store works through the `S3_*` settings.

## Database

Models live in `packages/core/src/podtok_core/db/models.py`; migrations in
`packages/core/migrations`. After changing a model run `make migration m="describe change"`,
review the generated file, then `make migrate`. A test fails if models and migrations drift.

## Transcription

`make transcribe` (or `uv run podtok-ingest transcribe [--backend deepgram|local] [--loop]`)
transcribes pending episodes. Pick the engine with `STT_BACKEND`:

| Backend | Setup | Notes |
| --- | --- | --- |
| `deepgram` (default) | `DEEPGRAM_API_KEY` in `.env` | Hosted; fast; words, punctuation and speakers in one call |
| `local` | `uv sync --all-packages --extra local-stt` | faster-whisper (`WHISPER_MODEL`, default `large-v3`) |
| `local` + speakers | also `--extra diarization` and `HF_TOKEN` | pyannote; accept the model's terms on Hugging Face first. `STT_DIARIZE=false` skips it |

Failed episodes are retried up to 3 times; see `episodes.transcript_error`. Each transcript
records the engine that produced it (`transcripts.engine`).

## Segmentation

`make segment` (or `uv run podtok-ingest segment [--checker claude|heuristic] [--loop]`) cuts
transcribed episodes into 3-15 minute segments at topic shifts. Each candidate's opening is
checked by Claude (`ANTHROPIC_API_KEY`, model `SEGMENTATION_MODEL`) for references to earlier
context, which also writes the title. To inspect one episode without saving anything:
`uv run podtok-ingest segment --episode <id> --dry-run`. The embedding model (MiniLM via
fastembed, ~90 MB) downloads on first use.

## Enrichment

`make enrich` (or `uv run podtok-ingest enrich [--limit 50] [--loop]`) fills in new segments:
topics (from the onboarding taxonomy), entities, needs-visuals and cut quality (one Claude
call, `ENRICHMENT_MODEL`, cached in `llm_cache`), the MiniLM embedding, explicit language,
speaking pace, and loudness / audio quality (decoded with PyAV; no system ffmpeg). It needs
`ANTHROPIC_API_KEY` and downloads each episode's audio once per batch.

## Safety checks and review

`make moderate` (or `uv run podtok-ingest moderate [--limit 50] [--loop]`) checks enriched
segments against the content policy (one Claude call over the full segment transcript,
`MODERATION_MODEL`, cached in `llm_cache`). A segment is approved into the test pool
automatically unless something needs a person: a policy score at or above
`MODERATION_THRESHOLD` (default 0.5), a top show, needs-visuals, failed enrichment, or a
failed check. Those wait in the review queue with `review_flags` saying why.

The review tool is at http://localhost:8000/admin/review (run `make api`). Sign in with an
account that has admin access: sign up, then `make admin EMAIL=you@example.com` (or
`uv run podtok-admin grant|revoke|list`). Its JSON routes are `GET /admin/review-queue`,
`GET /admin/segments/{id}` and `POST /admin/segments/{id}/review`.

## Spoken intros

`make intros` (or `uv run podtok-ingest intros [--backend openai|piper] [--limit 20] [--loop]`)
gives every approved segment a 3-5 second intro, "Show: topic, N minutes.". Claude writes
the topic (`INTRO_MODEL`); the voice is OpenAI TTS (`TTS_BACKEND=openai`, needs
`OPENAI_API_KEY`) or Piper running locally (`TTS_BACKEND=piper`, after
`uv sync --all-packages --extra local-tts`; the voice downloads on first use). Intros are
Ogg Opus files in the audio bucket under `intros/`, shared between identical scripts.

## Segment audio

`make publish` (or `uv run podtok-ingest publish [--limit 20] [--loop]`) cuts each approved
segment out of its episode, normalizes it to -16 LUFS (EBU R128, true peak under
-1.5 dBTP), encodes Opus (48 kHz mono, `SEGMENT_AUDIO_BITRATE`, default 48 kbps: about
350 KB a minute) and uploads it to `segments/{segment_id}.opus` in the audio bucket. All
done with PyAV's bundled FFmpeg; no ffmpeg install is needed.

## Retrieval

Segment embeddings are searched with pgvector HNSW (cosine) through
`podtok_ranking.retrieval.nearest_segments`. The index covers servable segments only
(approved, audio published). `make ann-bench` checks latency, recall and build time on
synthetic data inside a rolled-back transaction; run `make reindex` after bulk loads.

## Metrics

`make metrics` computes yesterday's v1 success metrics into `daily_metrics` and prints the
last 14 days (`DAYS=30 make metrics` to backfill). Run it daily (cron or a scheduler). The
Grafana dashboard at http://localhost:3000 charts the same table. Edit panels in
`infra/grafana/generate_dashboard.py` and re-run it.

## Tasks

Work is tracked with Task Master: `npx task-master list`, `npx task-master next`.
