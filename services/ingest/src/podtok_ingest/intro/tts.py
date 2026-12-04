"""Text to speech for intros, and turning the speech into a small Ogg Opus file.

Two engines behind one interface, picked with TTS_BACKEND:

- `openai`: OpenAI's speech API (gpt-4o-mini-tts by default), asked for raw 24 kHz PCM so
  nothing needs decoding;
- `piper`: Piper, open source, runs locally on CPU. The voice model is downloaded from
  Hugging Face on first use.

Speech is trimmed of leading and trailing silence (so the measured length is what the
listener hears), resampled to 48 kHz mono and encoded as Opus at 32 kbps with PyAV.
"""

import io
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import av
import numpy as np

log = logging.getLogger(__name__)

OPUS_RATE = 48_000
OPUS_BITRATE = 32_000
SILENCE_DB = -40.0  # relative to the peak
PAD_MS = 80  # kept around the speech when trimming


class TTSError(Exception):
    def __init__(self, message: str, *, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class Speech:
    samples: np.ndarray  # mono float32 in [-1, 1]
    sample_rate: int

    @property
    def duration_ms(self) -> int:
        return round(len(self.samples) * 1000 / self.sample_rate)


class Synthesizer(Protocol):
    # Identifies engine, model and voice; part of the cache key, so a voice change
    # produces new audio instead of reusing the old files.
    name: str

    def synthesize(self, text: str) -> Speech: ...


class OpenAISynthesizer:
    SAMPLE_RATE = 24_000  # the API's "pcm" format: 24 kHz, 16-bit, mono, little-endian

    def __init__(self, client, model: str, voice: str, instructions: str | None = None):
        self.client = client
        self.model = model
        self.voice = voice
        self.instructions = instructions
        self.name = f"openai:{model}:{voice}"

    def synthesize(self, text: str) -> Speech:
        import openai

        kwargs = {"instructions": self.instructions} if self.instructions else {}
        try:
            response = self.client.audio.speech.create(
                model=self.model, voice=self.voice, input=text, response_format="pcm", **kwargs
            )
            data = response.read()
        except (openai.RateLimitError, openai.InternalServerError) as exc:
            raise TTSError(f"OpenAI TTS: {exc}", retryable=True) from exc
        except openai.APIStatusError as exc:
            raise TTSError(
                f"OpenAI TTS {exc.status_code}: {exc}", retryable=exc.status_code >= 500
            ) from exc
        except openai.APIConnectionError as exc:
            raise TTSError(f"OpenAI TTS connection: {exc}", retryable=True) from exc
        if len(data) < 2:
            raise TTSError("OpenAI TTS returned no audio", retryable=True)
        pcm = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2")
        return Speech(pcm.astype(np.float32) / 32768.0, self.SAMPLE_RATE)


class PiperSynthesizer:
    def __init__(self, voice: str, data_dir: str | Path):
        self.voice_name = voice
        self.data_dir = Path(data_dir)
        self.name = f"piper:{voice}"
        self._voice = None

    def _load(self):
        if self._voice is None:
            from piper_tts import PiperVoice
            from piper_tts.download_voices import download_voice

            model = self.data_dir / f"{self.voice_name}.onnx"
            if not model.exists():
                log.info("downloading Piper voice %s to %s", self.voice_name, self.data_dir)
                self.data_dir.mkdir(parents=True, exist_ok=True)
                try:
                    download_voice(self.voice_name, self.data_dir)
                except Exception as exc:
                    raise TTSError(f"Piper voice download failed: {exc}", retryable=True) from exc
            self._voice = PiperVoice.load(model)
        return self._voice

    def synthesize(self, text: str) -> Speech:
        voice = self._load()
        chunks = list(voice.synthesize(text))
        if not chunks:
            raise TTSError("Piper produced no audio", retryable=False)
        samples = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
        return Speech(samples, chunks[0].sample_rate)


def trim_silence(speech: Speech) -> Speech:
    """Cut leading and trailing audio quieter than SILENCE_DB below the peak (10 ms frames)."""
    x = speech.samples
    frame = max(1, speech.sample_rate // 100)
    n = len(x) // frame
    if n == 0:
        return speech
    rms = np.sqrt(np.mean(x[: n * frame].reshape(n, frame) ** 2, axis=1))
    peak = float(rms.max())
    if peak <= 0:
        return Speech(x[:0], speech.sample_rate)
    loud = np.flatnonzero(rms >= peak * 10 ** (SILENCE_DB / 20))
    pad = speech.sample_rate * PAD_MS // 1000
    start = max(0, loud[0] * frame - pad)
    end = min(len(x), (loud[-1] + 1) * frame + pad)
    return Speech(x[start:end], speech.sample_rate)


def encode_opus(speech: Speech) -> bytes:
    """Ogg Opus, 48 kHz mono, OPUS_BITRATE."""
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="ogg") as out:
        stream = out.add_stream("libopus", rate=OPUS_RATE)
        stream.layout = "mono"
        stream.bit_rate = OPUS_BITRATE
        frame = av.AudioFrame.from_ndarray(
            np.clip(speech.samples, -1, 1).astype(np.float32).reshape(1, -1),
            format="flt",
            layout="mono",
        )
        frame.sample_rate = speech.sample_rate
        resampler = av.AudioResampler(format="s16", layout="mono", rate=OPUS_RATE)
        fifo = av.AudioFifo()
        for resampled in [*resampler.resample(frame), *resampler.resample(None)]:
            fifo.write(resampled)
        size = stream.codec_context.frame_size or 960
        while fifo.samples >= size:
            for packet in stream.encode(fifo.read(size)):
                out.mux(packet)
        if fifo.samples:
            for packet in stream.encode(fifo.read()):
                out.mux(packet)
        for packet in stream.encode(None):
            out.mux(packet)
    return buf.getvalue()


def decoded_duration_ms(data: bytes) -> int:
    """Length of an encoded file, by decoding it (used to check what was stored)."""
    samples = 0
    rate = OPUS_RATE
    with av.open(io.BytesIO(data)) as container:
        for frame in container.decode(audio=0):
            samples += frame.samples
            rate = frame.sample_rate
    return round(samples * 1000 / rate)
