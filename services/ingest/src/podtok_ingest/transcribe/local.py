"""Local backend: faster-whisper for words + timestamps, pyannote for speaker diarization.

Both are optional installs (`uv sync --extra local-stt` in services/ingest):
- faster-whisper runs on CPU (int8) or an NVIDIA GPU; it decodes audio itself (bundled
  FFmpeg libraries via PyAV), so no system ffmpeg is needed.
- pyannote needs PyTorch and a Hugging Face token with the model's terms accepted. Without
  it (or with diarization off) words have no speaker.
"""

import logging
from collections.abc import Callable
from typing import Any, Protocol

from podtok_ingest.transcribe.base import (
    AudioSource,
    SpeakerTurn,
    TranscriptionError,
    TranscriptResult,
    Word,
    assign_speakers,
    normalize_speakers,
)

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
DEFAULT_DIARIZATION_MODEL = "pyannote/speaker-diarization-3.1"


class Diarizer(Protocol):
    def __call__(self, audio: Any, sample_rate: int) -> list[SpeakerTurn]: ...


class PyannoteDiarizer:
    """Loads the pyannote pipeline on first use."""

    def __init__(self, hf_token: str, model: str = DEFAULT_DIARIZATION_MODEL):
        if not hf_token:
            raise ValueError("HF_TOKEN is required for pyannote diarization")
        self.hf_token = hf_token
        self.model = model
        self._pipeline = None

    def _load(self):
        try:
            from pyannote.audio import Pipeline
        except ImportError as exc:  # pragma: no cover - depends on optional install
            raise TranscriptionError(
                "pyannote.audio is not installed (uv sync --extra diarization)", retryable=False
            ) from exc
        try:  # pyannote >= 4 takes `token`, 3.x takes `use_auth_token`
            pipeline = Pipeline.from_pretrained(self.model, token=self.hf_token)
        except TypeError:
            pipeline = Pipeline.from_pretrained(self.model, use_auth_token=self.hf_token)
        if pipeline is None:
            raise TranscriptionError(
                f"Could not load {self.model}; accept its terms on huggingface.co",
                retryable=False,
            )
        return pipeline

    def __call__(self, audio: Any, sample_rate: int) -> list[SpeakerTurn]:
        import torch

        if self._pipeline is None:
            self._pipeline = self._load()
        waveform = torch.from_numpy(audio).unsqueeze(0)  # (channel, time)
        output = self._pipeline({"waveform": waveform, "sample_rate": sample_rate})
        annotation = getattr(output, "speaker_diarization", output)  # pyannote 4 vs 3
        return [
            SpeakerTurn(round(turn.start * 1000), round(turn.end * 1000), str(label))
            for turn, _, label in annotation.itertracks(yield_label=True)
        ]


def _default_model_factory(model_size: str, device: str, compute_type: str):
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:  # pragma: no cover - depends on optional install
        raise TranscriptionError(
            "faster-whisper is not installed (uv sync --extra local-stt)", retryable=False
        ) from exc
    return WhisperModel(model_size, device=device, compute_type=compute_type)


def _default_decoder(path: str) -> Any:
    from faster_whisper import decode_audio

    return decode_audio(path, sampling_rate=SAMPLE_RATE)


class LocalWhisperTranscriber:
    name = "local"
    needs_local_file = True

    def __init__(
        self,
        *,
        model_size: str = "large-v3",
        device: str = "auto",
        compute_type: str = "int8",
        diarizer: Diarizer | None = None,
        model_factory: Callable[[str, str, str], Any] = _default_model_factory,
        decoder: Callable[[str], Any] = _default_decoder,
    ):
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.diarizer = diarizer
        self.model_factory = model_factory
        self.decoder = decoder
        self._model = None

    @property
    def engine(self) -> str:
        suffix = "+pyannote" if self.diarizer else ""
        return f"faster-whisper:{self.model_size}{suffix}"

    def _whisper(self):
        if self._model is None:
            log.info("loading faster-whisper %s on %s", self.model_size, self.device)
            self._model = self.model_factory(self.model_size, self.device, self.compute_type)
        return self._model

    def transcribe(self, audio: AudioSource) -> TranscriptResult:
        if audio.path is None:
            raise ValueError("local transcription needs a downloaded file")
        try:
            samples = self.decoder(str(audio.path))
        except Exception as exc:
            raise TranscriptionError(f"Could not decode audio: {exc}", retryable=False) from exc

        segments, info = self._whisper().transcribe(
            samples, word_timestamps=True, vad_filter=True, beam_size=5
        )
        words: list[Word] = []
        for segment in segments:  # a generator: transcription happens while iterating
            for w in segment.words or []:
                text = w.word.strip()
                if text:
                    words.append(
                        {
                            "word": text,
                            "start_ms": round(w.start * 1000),
                            "end_ms": round(w.end * 1000),
                            "speaker": None,
                        }
                    )

        if self.diarizer is not None and words:
            turns = self.diarizer(samples, SAMPLE_RATE)
            words = normalize_speakers(assign_speakers(words, turns))

        return TranscriptResult(
            words=words, language=getattr(info, "language", None), engine=self.engine
        )
