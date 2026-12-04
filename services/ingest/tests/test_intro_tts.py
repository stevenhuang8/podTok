import json
from pathlib import Path

import httpx2
import numpy as np
import openai
import pytest

from podtok_core import get_settings
from podtok_ingest.intro.tts import (
    OpenAISynthesizer,
    PiperSynthesizer,
    Speech,
    TTSError,
    decoded_duration_ms,
    encode_opus,
    trim_silence,
)


def tone(seconds, rate=24_000, amplitude=0.3, lead=0.0, tail=0.0, noise=0.0):
    t = np.arange(int(seconds * rate)) / rate
    x = amplitude * np.sin(2 * np.pi * 220 * t)
    x = np.concatenate([np.zeros(int(lead * rate)), x, np.zeros(int(tail * rate))])
    if noise:
        x = x + noise * np.random.default_rng(0).standard_normal(len(x))
    return Speech(x.astype(np.float32), rate)


def test_trim_silence_keeps_padding():
    trimmed = trim_silence(tone(2.0, lead=0.5, tail=1.0, noise=0.0005))
    assert 2_140 <= trimmed.duration_ms <= 2_180  # 2 s of tone + ~80 ms either side
    assert trim_silence(tone(2.0)).duration_ms == 2_000  # nothing to trim
    assert trim_silence(Speech(np.zeros(24_000, np.float32), 24_000)).duration_ms == 0


@pytest.mark.parametrize("rate", [22_050, 24_000, 48_000])
def test_opus_round_trip(rate):
    speech = tone(3.2, rate=rate)
    data = encode_opus(speech)
    assert data[:4] == b"OggS" and b"OpusHead" in data[:100]
    assert abs(decoded_duration_ms(data) - 3_200) <= 25
    assert len(data) < 3.2 * 32_000 / 8 * 1.3  # about 32 kbps


def synth(handler):
    requests = []

    def record(request):
        requests.append(request)
        return handler(request)

    client = openai.OpenAI(
        api_key="sk-test",
        max_retries=0,
        http_client=openai.DefaultHttpxClient(transport=httpx2.MockTransport(record)),
    )
    return OpenAISynthesizer(client, "gpt-4o-mini-tts", "alloy", "Read calmly."), requests


def test_openai_request_and_pcm():
    pcm = (tone(1.5).samples * 32767).astype("<i2").tobytes()
    s, requests = synth(lambda r: httpx2.Response(200, content=pcm))
    speech = s.synthesize("Planet Money: the price of eggs, 6 minutes.")
    assert speech.sample_rate == 24_000 and speech.duration_ms == 1_500
    assert np.abs(speech.samples).max() == pytest.approx(0.3, abs=0.01)
    body = json.loads(requests[0].content)
    assert requests[0].url.path.endswith("/audio/speech")
    assert body == {
        "model": "gpt-4o-mini-tts",
        "voice": "alloy",
        "input": "Planet Money: the price of eggs, 6 minutes.",
        "response_format": "pcm",
        "instructions": "Read calmly.",
    }
    assert s.name == "openai:gpt-4o-mini-tts:alloy"


@pytest.mark.parametrize(
    ("status", "retryable"), [(429, True), (500, True), (400, False), (401, False)]
)
def test_openai_errors(status, retryable):
    s, _ = synth(lambda r: httpx2.Response(status, json={"error": {"message": "boom"}}))
    with pytest.raises(TTSError) as info:
        s.synthesize("hi")
    assert info.value.retryable is retryable


def test_openai_empty_audio_is_retryable():
    s, _ = synth(lambda r: httpx2.Response(200, content=b""))
    with pytest.raises(TTSError) as info:
        s.synthesize("hi")
    assert info.value.retryable


def _piper():
    pytest.importorskip("piper_tts")
    settings = get_settings()
    if not (Path(settings.piper_data_dir) / f"{settings.piper_voice}.onnx").exists():
        pytest.skip("Piper voice not downloaded (run `make intros` with TTS_BACKEND=piper once)")
    return PiperSynthesizer(settings.piper_voice, settings.piper_data_dir)


@pytest.mark.parametrize(
    "text",
    [
        "How I Built This: the founding of Airbnb, 8 minutes.",
        "Bob's Burgers & Fries: 1999's dot-com crash, 12 minutes.",
        "99% Invisible: the A-10 Warthog's 30mm gun, 1 minute.",
    ],
)
def test_piper_speaks_special_characters(text):
    speech = trim_silence(_piper().synthesize(text))
    assert speech.sample_rate == 22_050
    assert 2_000 < speech.duration_ms < 7_000
    assert np.abs(speech.samples).max() > 0.1
