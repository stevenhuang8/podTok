"""Hosted backend: Deepgram pre-recorded transcription with word timestamps and diarization.

https://developers.deepgram.com/reference/speech-to-text-api/listen
"""

from typing import Any

import httpx

from podtok_ingest.transcribe.base import (
    AudioSource,
    TranscriptionError,
    TranscriptResult,
    Word,
    normalize_speakers,
)

DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"
# Long episodes take a few minutes to process; Deepgram holds the connection open.
REQUEST_TIMEOUT_S = 900
_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class RemoteFetchError(TranscriptionError):
    """Deepgram couldn't download the audio URL; uploading the file may work."""

    def __init__(self, message: str):
        super().__init__(message, retryable=True)


class DeepgramTranscriber:
    name = "deepgram"
    needs_local_file = False

    def __init__(self, api_key: str, *, model: str = "nova-3", client: httpx.Client | None = None):
        if not api_key:
            raise ValueError("DEEPGRAM_API_KEY is not set")
        self.model = model
        self.client = client or httpx.Client(timeout=REQUEST_TIMEOUT_S)
        self.headers = {"Authorization": f"Token {api_key}"}
        self.params = {
            "model": model,
            "smart_format": "true",  # punctuation + capitalisation; sentences end in . ? !
            "punctuate": "true",
            "diarize": "true",
            "detect_language": "true",
        }

    def transcribe(self, audio: AudioSource) -> TranscriptResult:
        try:
            if audio.path is not None:
                with audio.path.open("rb") as f:
                    resp = self.client.post(
                        DEEPGRAM_URL,
                        params=self.params,
                        headers={**self.headers, "Content-Type": "application/octet-stream"},
                        content=f,
                    )
            else:
                resp = self.client.post(
                    DEEPGRAM_URL, params=self.params, headers=self.headers, json={"url": audio.url}
                )
        except httpx.HTTPError as exc:
            raise TranscriptionError(f"Deepgram request failed: {exc}", retryable=True) from exc

        if resp.status_code != 200:
            detail = _error_detail(resp)
            if resp.status_code == 400 and audio.path is None and "remote" in detail.lower():
                raise RemoteFetchError(f"Deepgram could not fetch the audio URL: {detail}")
            raise TranscriptionError(
                f"Deepgram returned {resp.status_code}: {detail}",
                retryable=resp.status_code in _RETRYABLE_STATUS,
            )
        return parse_response(resp.json(), engine=f"deepgram:{self.model}")


def _error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:300]
    return str(body.get("err_msg") or body.get("err_code") or body)[:300]


def parse_response(body: dict[str, Any], *, engine: str) -> TranscriptResult:
    try:
        channel = body["results"]["channels"][0]
        alternative = channel["alternatives"][0]
    except (KeyError, IndexError, TypeError) as exc:
        raise TranscriptionError("Unexpected Deepgram response shape", retryable=False) from exc

    words: list[Word] = []
    for w in alternative.get("words", []):
        text = (w.get("punctuated_word") or w.get("word") or "").strip()
        if not text:
            continue
        speaker = w.get("speaker")
        words.append(
            {
                "word": text,
                "start_ms": round(float(w["start"]) * 1000),
                "end_ms": round(float(w["end"]) * 1000),
                "speaker": None if speaker is None else str(speaker),
            }
        )
    return TranscriptResult(
        words=normalize_speakers(words),
        language=channel.get("detected_language"),
        engine=engine,
    )
