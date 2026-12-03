"""The speech-to-text interface shared by every backend.

A backend turns one episode's audio into words with millisecond timestamps and speaker
labels, in the shape stored in `transcripts.words`:

    [{"word": "Hello,", "start_ms": 0, "end_ms": 420, "speaker": "S1"}, ...]

Words keep their punctuation (segmentation splits sentences on it). Speakers are normalised
to "S1", "S2", ... in order of first appearance, whatever labels the backend uses.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypedDict


class Word(TypedDict):
    word: str
    start_ms: int
    end_ms: int
    speaker: str | None


@dataclass(frozen=True)
class AudioSource:
    """Where to read an episode's audio. `path` is set only for backends that need a file."""

    url: str
    path: Path | None = None


@dataclass(frozen=True)
class TranscriptResult:
    words: list[Word]
    language: str | None
    engine: str  # backend and model, e.g. "deepgram:nova-3" or "faster-whisper:large-v3"


class TranscriptionError(Exception):
    """Transcription failed. `retryable` says whether trying again later may succeed."""

    def __init__(self, message: str, *, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


class Transcriber(Protocol):
    name: str
    # True if the backend reads a local file (the worker downloads the audio first);
    # False if it fetches `AudioSource.url` itself.
    needs_local_file: bool

    def transcribe(self, audio: AudioSource) -> TranscriptResult: ...


@dataclass(frozen=True)
class SpeakerTurn:
    start_ms: int
    end_ms: int
    speaker: str


def normalize_speakers(words: Iterable[Word]) -> list[Word]:
    """Relabel speakers as S1, S2, ... in order of first appearance."""
    labels: dict[str, str] = {}
    out: list[Word] = []
    for w in words:
        speaker = w["speaker"]
        if speaker is not None:
            speaker = labels.setdefault(speaker, f"S{len(labels) + 1}")
        out.append({**w, "speaker": speaker})
    return out


def assign_speakers(words: Sequence[Word], turns: Sequence[SpeakerTurn]) -> list[Word]:
    """Label each word with the diarization turn it overlaps most.

    Words that overlap no turn (diarizers drop short pauses) take the nearest turn's
    speaker. With no turns at all, speakers stay None.
    """
    if not turns:
        return [{**w, "speaker": None} for w in words]
    ordered = sorted(turns, key=lambda t: t.start_ms)
    out: list[Word] = []
    i = 0  # first turn that may still overlap; words are processed in time order
    for w in sorted(words, key=lambda w: w["start_ms"]):
        while i < len(ordered) and ordered[i].end_ms <= w["start_ms"]:
            i += 1
        best, best_overlap = None, 0
        for t in ordered[max(i - 1, 0) :]:
            if t.start_ms >= w["end_ms"]:
                break
            overlap = min(t.end_ms, w["end_ms"]) - max(t.start_ms, w["start_ms"])
            if overlap > best_overlap:
                best, best_overlap = t, overlap
        if best is None:
            mid = (w["start_ms"] + w["end_ms"]) / 2
            best = min(
                ordered,
                key=lambda t: (
                    0
                    if t.start_ms <= mid <= t.end_ms
                    else min(abs(t.start_ms - mid), abs(t.end_ms - mid))
                ),
            )
        out.append({**w, "speaker": best.speaker})
    return out
