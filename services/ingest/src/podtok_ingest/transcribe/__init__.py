"""Speech-to-text: a backend-neutral interface with hosted (Deepgram) and local
(faster-whisper + pyannote) implementations. STT_BACKEND chooses one per run."""

from podtok_core import Settings, get_settings
from podtok_ingest.transcribe.base import (
    AudioSource,
    Transcriber,
    TranscriptionError,
    TranscriptResult,
    Word,
)

BACKENDS = ("deepgram", "local")


def get_transcriber(backend: str | None = None, settings: Settings | None = None) -> Transcriber:
    settings = settings or get_settings()
    backend = (backend or settings.stt_backend).lower()
    if backend == "deepgram":
        from podtok_ingest.transcribe.deepgram import DeepgramTranscriber

        return DeepgramTranscriber(settings.deepgram_api_key or "", model=settings.deepgram_model)
    if backend == "local":
        from podtok_ingest.transcribe.local import LocalWhisperTranscriber, PyannoteDiarizer

        diarizer = None
        if settings.stt_diarize:
            diarizer = PyannoteDiarizer(settings.hf_token or "", settings.diarization_model)
        return LocalWhisperTranscriber(
            model_size=settings.whisper_model,
            device=settings.whisper_device,
            compute_type=settings.whisper_compute_type,
            diarizer=diarizer,
        )
    raise ValueError(f"Unknown STT backend {backend!r}; choose one of {', '.join(BACKENDS)}")


__all__ = [
    "BACKENDS",
    "AudioSource",
    "Transcriber",
    "TranscriptResult",
    "TranscriptionError",
    "Word",
    "get_transcriber",
]
