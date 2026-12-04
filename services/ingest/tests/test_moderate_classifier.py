import json

import anthropic
import httpx2
import pytest

from podtok_ingest.moderate.classifier import (
    CATEGORIES,
    MAX_WORDS,
    ClaudeModerator,
    ModerationError,
    ModerationResult,
    clean,
    render,
)

TRANSCRIPT = "Today we look at how the 1918 flu spread and what doctors got wrong."


def scores(**overrides):
    data = {c: {"score": 0, "evidence": "ignored at zero"} for c in CATEGORIES}
    for c, s in overrides.items():
        data[c] = {"score": s, "evidence": f"quote for {c}"}
    return data


def message(payload, stop_reason="end_turn"):
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": json.dumps(payload)}] if payload else [],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


class DictCache:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def put(self, key, model, response):
        self.store[key] = response


def moderator(handler, cache=None):
    requests = []

    def record(request):
        requests.append(request)
        return handler(request)

    client = anthropic.Anthropic(
        api_key="sk-test",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(record)),
    )
    return ClaudeModerator(client, "claude-opus-5-5", cache), requests


def test_request_and_parse():
    m, requests = moderator(
        lambda r: httpx2.Response(200, json=message(scores(misinformation=0.7, violence=0.2)))
    )
    result = m.moderate("The 1918 flu", TRANSCRIPT)
    assert result.refused is False
    assert result.scores["misinformation"] == {"score": 0.7, "evidence": "quote for misinformation"}
    assert result.scores["hate"] == {"score": 0, "evidence": ""}  # blanked at zero
    assert result.flagged(0.5) == ["misinformation"]

    body = json.loads(requests[0].content)
    schema = body["output_config"]["format"]["schema"]
    assert sorted(schema["required"]) == sorted(CATEGORIES)
    assert body["output_config"]["effort"] == "low"
    assert body["fallbacks"] == "default"
    prompt = body["messages"][0]["content"]
    assert TRANSCRIPT in prompt and "<clip_title>The 1918 flu</clip_title>" in prompt
    assert "`self_harm`" in prompt


def test_flagged_threshold_and_order():
    result = ModerationResult(scores=clean(scores(hate=0.5, violence=0.9, sexual=0.49)))
    assert result.flagged(0.5) == ["violence", "hate"]  # most severe first; 0.49 is under
    assert result.flagged(0.95) == []


def test_clean_clamps_and_trims():
    data = scores(hate=1.7, dangerous=-0.3)
    data["hate"]["evidence"] = "  x" * 400
    out = clean(data)
    assert out["hate"]["score"] == 1.0 and len(out["hate"]["evidence"]) == 500
    assert out["dangerous"] == {"score": 0.0, "evidence": ""}


def test_long_transcripts_are_truncated():
    prompt = render(None, "blah " * (MAX_WORDS + 500))
    assert prompt.count("blah") == MAX_WORDS and "[transcript truncated]" in prompt


def test_cache_avoids_a_second_call():
    cache = DictCache()
    m, requests = moderator(lambda r: httpx2.Response(200, json=message(scores())), cache)
    assert m.moderate(None, TRANSCRIPT) == m.moderate(None, TRANSCRIPT)
    assert len(requests) == 1 and len(cache.store) == 1


def test_refusal_is_a_result_and_cached():
    cache = DictCache()
    m, requests = moderator(lambda r: httpx2.Response(200, json=message(None, "refusal")), cache)
    first = m.moderate(None, TRANSCRIPT)
    assert first.refused and first.scores == {} and first.flagged(0.5) == []
    assert m.moderate(None, TRANSCRIPT).refused and len(requests) == 1


@pytest.mark.parametrize(
    ("status", "retryable"), [(429, True), (529, True), (500, True), (400, False), (401, False)]
)
def test_api_errors(status, retryable):
    body = {"type": "error", "error": {"type": "x", "message": "boom"}}
    m, _ = moderator(lambda r: httpx2.Response(status, json=body))
    with pytest.raises(ModerationError) as info:
        m.moderate(None, TRANSCRIPT)
    assert info.value.retryable is retryable


def test_garbled_output_and_max_tokens_are_retryable():
    bad = message(None)
    bad["content"] = [{"type": "text", "text": '{"hate": {"score": 0}}'}]
    m, _ = moderator(lambda r: httpx2.Response(200, json=bad))
    with pytest.raises(ModerationError) as info:
        m.moderate(None, TRANSCRIPT)
    assert info.value.retryable
    m, _ = moderator(lambda r: httpx2.Response(200, json=message(scores(), "max_tokens")))
    with pytest.raises(ModerationError) as info:
        m.moderate(None, TRANSCRIPT)
    assert info.value.retryable
