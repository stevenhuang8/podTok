import json
from types import SimpleNamespace

import httpx
import pytest

from podtok_core import Settings
from podtok_ingest.transcribe import get_transcriber
from podtok_ingest.transcribe.base import (
    AudioSource,
    SpeakerTurn,
    TranscriptionError,
    assign_speakers,
    normalize_speakers,
)
from podtok_ingest.transcribe.deepgram import (
    DEEPGRAM_URL,
    DeepgramTranscriber,
    RemoteFetchError,
    parse_response,
)
from podtok_ingest.transcribe.local import LocalWhisperTranscriber


def w(word, start, end, speaker=None):
    return {"word": word, "start_ms": start, "end_ms": end, "speaker": speaker}


# --- speaker helpers -----------------------------------------------------------------


def test_normalize_speakers_orders_by_first_appearance():
    words = [w("a", 0, 1, "7"), w("b", 1, 2, "2"), w("c", 2, 3, "7"), w("d", 3, 4, None)]
    assert [x["speaker"] for x in normalize_speakers(words)] == ["S1", "S2", "S1", None]


def test_assign_speakers_by_overlap_and_nearest_turn():
    turns = [SpeakerTurn(0, 1000, "A"), SpeakerTurn(1000, 2000, "B"), SpeakerTurn(3000, 4000, "A")]
    words = [
        w("hi", 100, 400),  # inside A
        w("there", 900, 1300),  # 100 ms in A, 300 ms in B -> B
        w("um", 2400, 2500),  # in a gap, nearer to B's end (2000) than A's start (3000)
        w("yes", 2800, 2900),  # gap, nearer to A (3000)
        w("ok", 3500, 3600),
    ]
    assert [x["speaker"] for x in assign_speakers(words, turns)] == ["A", "B", "B", "A", "A"]


def test_assign_speakers_without_turns():
    assert assign_speakers([w("hi", 0, 1, "x")], [])[0]["speaker"] is None


def test_assign_speakers_with_overlapping_turns():
    # Cross-talk: B's long turn spans A's short interjection.
    turns = [SpeakerTurn(0, 5000, "B"), SpeakerTurn(1000, 1500, "A")]
    words = [w("right", 1000, 1400), w("so", 2000, 2300)]
    # "right" overlaps both by 400 ms; the first maximum (B, earlier start) wins.
    assert [x["speaker"] for x in assign_speakers(words, turns)] == ["B", "B"]


# --- Deepgram ------------------------------------------------------------------------

DEEPGRAM_BODY = {
    "metadata": {"duration": 3.2},
    "results": {
        "channels": [
            {
                "detected_language": "en",
                "alternatives": [
                    {
                        "transcript": "Welcome back. Thanks!",
                        "words": [
                            {
                                "word": "welcome",
                                "punctuated_word": "Welcome",
                                "start": 0.08,
                                "end": 0.4,
                                "speaker": 1,
                            },
                            {
                                "word": "back",
                                "punctuated_word": "back.",
                                "start": 0.4,
                                "end": 0.72,
                                "speaker": 1,
                            },
                            {
                                "word": "thanks",
                                "punctuated_word": "Thanks!",
                                "start": 1.5,
                                "end": 1.9,
                                "speaker": 0,
                            },
                        ],
                    }
                ],
            }
        ]
    },
}


def deepgram(handler) -> tuple[DeepgramTranscriber, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(record))
    return DeepgramTranscriber("dg-key", client=client), requests


def test_deepgram_sends_url_and_parses_words():
    stt, requests = deepgram(lambda r: httpx.Response(200, json=DEEPGRAM_BODY))
    result = stt.transcribe(AudioSource("https://cdn.example.com/ep.mp3"))

    (req,) = requests
    assert str(req.url).startswith(DEEPGRAM_URL)
    assert req.headers["Authorization"] == "Token dg-key"
    assert req.url.params["model"] == "nova-3"
    assert req.url.params["diarize"] == "true"
    assert req.url.params["smart_format"] == "true"
    assert json.loads(req.content) == {"url": "https://cdn.example.com/ep.mp3"}

    assert result.words == [
        w("Welcome", 80, 400, "S1"),
        w("back.", 400, 720, "S1"),
        w("Thanks!", 1500, 1900, "S2"),
    ]
    assert result.language == "en"
    assert result.engine == "deepgram:nova-3"


def test_deepgram_uploads_file_when_given_a_path(tmp_path):
    audio = tmp_path / "ep.mp3"
    audio.write_bytes(b"ID3 fake mp3 bytes")
    stt, requests = deepgram(lambda r: httpx.Response(200, json=DEEPGRAM_BODY))
    stt.transcribe(AudioSource("https://cdn.example.com/ep.mp3", audio))
    assert requests[0].headers["Content-Type"] == "application/octet-stream"
    assert requests[0].content == b"ID3 fake mp3 bytes"


@pytest.mark.parametrize(
    ("status", "body", "retryable", "remote"),
    [
        (429, {"err_msg": "Too many requests"}, True, False),
        (503, {"err_msg": "Unavailable"}, True, False),
        (401, {"err_msg": "Invalid credentials"}, False, False),
        (400, {"err_code": "Bad Request", "err_msg": "Unsupported audio format"}, False, False),
        (400, {"err_msg": "Failed to fetch remote content: 403"}, True, True),
    ],
)
def test_deepgram_errors(status, body, retryable, remote):
    stt, _ = deepgram(lambda r: httpx.Response(status, json=body))
    with pytest.raises(TranscriptionError) as info:
        stt.transcribe(AudioSource("https://cdn.example.com/ep.mp3"))
    assert info.value.retryable is retryable
    assert isinstance(info.value, RemoteFetchError) is remote


def test_deepgram_network_error_is_retryable():
    def boom(request):
        raise httpx.ConnectError("no route")

    stt, _ = deepgram(boom)
    with pytest.raises(TranscriptionError) as info:
        stt.transcribe(AudioSource("https://cdn.example.com/ep.mp3"))
    assert info.value.retryable


def test_deepgram_unexpected_shape():
    with pytest.raises(TranscriptionError):
        parse_response({"results": {}}, engine="deepgram:x")


def test_deepgram_requires_key():
    with pytest.raises(ValueError):
        DeepgramTranscriber("")


# --- local (faster-whisper + diarizer), with fakes -----------------------------------


class FakeWhisper:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, **kwargs):
        self.calls.append(kwargs)
        word = lambda text, s, e: SimpleNamespace(word=text, start=s, end=e, probability=0.9)  # noqa: E731
        segments = iter(
            [
                SimpleNamespace(words=[word(" Hello", 0.0, 0.4), word(" there.", 0.4, 0.9)]),
                SimpleNamespace(words=[word(" Hi!", 1.2, 1.5), word(" ", 1.5, 1.5)]),
            ]
        )
        return segments, SimpleNamespace(language="en")


def local(diarizer=None, decoder=None):
    model = FakeWhisper()
    factory_calls = []

    def factory(*args):
        factory_calls.append(args)
        return model

    stt = LocalWhisperTranscriber(
        model_size="tiny",
        diarizer=diarizer,
        model_factory=factory,
        decoder=decoder or (lambda path: [0.0] * 16_000),
    )
    return stt, model, factory_calls


def test_local_words_without_diarization(tmp_path):
    stt, model, factory_calls = local()
    result = stt.transcribe(AudioSource("u", tmp_path / "a.mp3"))
    assert result.words == [
        w("Hello", 0, 400),
        w("there.", 400, 900),
        w("Hi!", 1200, 1500),
    ]
    assert result.language == "en"
    assert result.engine == "faster-whisper:tiny"
    assert model.calls[0]["word_timestamps"] is True
    stt.transcribe(AudioSource("u", tmp_path / "a.mp3"))
    assert len(factory_calls) == 1  # model loaded once


def test_local_with_diarization(tmp_path):
    seen = {}

    def diarizer(audio, sample_rate):
        seen["rate"] = sample_rate
        return [SpeakerTurn(0, 1000, "SPEAKER_03"), SpeakerTurn(1000, 2000, "SPEAKER_00")]

    stt, _, _ = local(diarizer)
    result = stt.transcribe(AudioSource("u", tmp_path / "a.mp3"))
    assert [x["speaker"] for x in result.words] == ["S1", "S1", "S2"]
    assert result.engine == "faster-whisper:tiny+pyannote"
    assert seen["rate"] == 16_000


def test_local_undecodable_audio_is_permanent(tmp_path):
    def bad(path):
        raise RuntimeError("Invalid data found when processing input")

    stt, _, _ = local(decoder=bad)
    with pytest.raises(TranscriptionError) as info:
        stt.transcribe(AudioSource("u", tmp_path / "a.mp3"))
    assert not info.value.retryable


def test_local_needs_a_file():
    stt, _, _ = local()
    with pytest.raises(ValueError):
        stt.transcribe(AudioSource("https://cdn.example.com/a.mp3"))


# --- backend selection ---------------------------------------------------------------


def test_get_transcriber_selects_backend():
    settings = Settings(deepgram_api_key="k", stt_diarize=False)
    assert get_transcriber("deepgram", settings).name == "deepgram"
    local_stt = get_transcriber("local", settings)
    assert local_stt.name == "local" and local_stt.needs_local_file
    with pytest.raises(ValueError):
        get_transcriber("whisper-cloud", settings)


def test_get_transcriber_explains_missing_credentials():
    with pytest.raises(ValueError, match="DEEPGRAM_API_KEY"):
        get_transcriber("deepgram", Settings(deepgram_api_key=None))
    with pytest.raises(ValueError, match="HF_TOKEN"):
        get_transcriber("local", Settings(stt_diarize=True, hf_token=None))


def test_default_backend_comes_from_settings():
    assert get_transcriber(None, Settings(stt_backend="local", stt_diarize=False)).name == "local"
