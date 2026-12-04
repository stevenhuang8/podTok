"""Environment-driven settings shared by every pod_tok Python service.

Values come from environment variables, falling back to the repo-root `.env` file.
See `.env.example` for the full list.
"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# packages/core/src/podtok_core/config.py -> repo root is four parents up.
_REPO_ROOT = Path(__file__).resolve().parents[4]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "local"

    # Postgres (with pgvector)
    database_url: str = "postgresql+psycopg://podtok:podtok@localhost:5432/podtok"

    # Redis (online features, event streams, job queue)
    redis_url: str = "redis://localhost:6379/0"

    # S3-compatible object storage (SeaweedFS locally)
    s3_endpoint_url: str = "http://localhost:9000"
    s3_access_key: str = "podtok"
    s3_secret_key: str = "podtok-secret"
    s3_bucket_audio: str = "podtok-audio"
    s3_public_base_url: str = "http://localhost:9000/podtok-audio"

    # API auth. jwt_secret must be set outside ENV=local.
    jwt_secret: str | None = None
    jwt_ttl_days: int = 7
    # Comma-separated OAuth client IDs accepted as the ID token audience.
    # Apple: the app's bundle ID (and Services ID for web). Google: iOS/Android/web client IDs.
    apple_client_ids: str = ""
    google_client_ids: str = ""

    # AI providers
    anthropic_api_key: str | None = None

    # Speech-to-text (task 4). STT_BACKEND picks the engine: "deepgram" (hosted) or
    # "local" (faster-whisper + optional pyannote diarization).
    stt_backend: str = "deepgram"
    deepgram_api_key: str | None = None
    deepgram_model: str = "nova-3"
    whisper_model: str = "large-v3"
    whisper_device: str = "auto"  # auto | cpu | cuda
    whisper_compute_type: str = "int8"  # int8 on CPU; float16 on GPU
    stt_diarize: bool = True  # local backend: run pyannote (needs HF_TOKEN)
    hf_token: str | None = None
    diarization_model: str = "pyannote/speaker-diarization-3.1"

    # Segmentation (task 5). The embedding model must produce EMBEDDING_DIM (384) vectors;
    # enrichment (task 6) reuses it for segments.embedding.
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    # Claude model for the context-dependence check and segment titles.
    segmentation_model: str = "claude-opus-5-5"
    # Claude model for enrichment (topics, entities, needs-visuals, cut quality; task 6).
    enrichment_model: str = "claude-opus-5-5"
    # Safety checks (task 7): Claude model, and the category score (0-1) at or above which
    # a segment goes to human review instead of being approved automatically.
    moderation_model: str = "claude-opus-5-5"
    moderation_threshold: float = 0.5

    # Spoken intros (task 8). Claude writes the topic phrase; TTS_BACKEND picks the voice
    # engine: "openai" (hosted, needs OPENAI_API_KEY) or "piper" (local, the local-tts extra).
    intro_model: str = "claude-opus-5-5"
    intro_max_ms: int = 7_000  # longer intros are regenerated with a shorter script
    tts_backend: str = "openai"
    openai_api_key: str | None = None
    openai_tts_model: str = "gpt-4o-mini-tts"
    openai_tts_voice: str = "alloy"
    piper_voice: str = "en_US-lessac-medium"
    piper_data_dir: str = str(Path.home() / ".cache" / "podtok" / "piper")

    # RSS (task 3/11): on a show's first successful poll, only its newest N episodes are
    # queued for transcription; older ones are stored as transcript_status = skipped, so
    # adding a show doesn't transcribe its whole back catalog.
    rss_backlog_episodes: int = 10

    # Segment audio (task 9): Opus bitrate of the published files (loudness target -16 LUFS).
    segment_audio_bitrate: int = 48_000


@lru_cache
def get_settings() -> Settings:
    return Settings()
