import json

import anthropic
import httpx2
import pytest

from podtok_ingest.enrich.analysis import (
    AnalysisError,
    ClaudeAnalyzer,
    LLMCacheStore,
    SegmentText,
    clean,
    render,
)

TOPICS = [("science", "Science"), ("technology", "Technology"), ("history", "History")]
TEXT = SegmentText(
    title="Why bridges are tested in wind tunnels",
    before="and that was the end of the first story.",
    start="Wind tunnel testing became standard after Tacoma Narrows.",
    middle="Engineers build a scale model of the deck.",
    end="And that is why modern decks look like wings.",
    after="Now, our next guest.",
)
GOOD = {
    "topics": ["science", "history", "not-a-topic", "science"],
    "entities": [
        {"name": "Tacoma Narrows Bridge", "type": "place"},
        {"name": "tacoma narrows bridge", "type": "place"},
        {"name": "  ", "type": "concept"},
        {"name": "Wind tunnel testing", "type": "concept"},
    ],
    "needs_visuals": False,
    "visuals_evidence": "ignored when false",
    "start_quality": 0.9,
    "end_quality": 1.4,
}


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


class DictCache(LLMCacheStore):
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def put(self, key, model, response):
        self.store[key] = response


def analyzer(handler, cache=None):
    requests = []

    def record(request):
        requests.append(request)
        return handler(request)

    client = anthropic.Anthropic(
        api_key="sk-test",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(record)),
    )
    return ClaudeAnalyzer(client, "claude-opus-5-5", cache), requests


def test_request_parse_and_clean():
    a, requests = analyzer(lambda r: httpx2.Response(200, json=message(GOOD)))
    result = a.analyze(TEXT, TOPICS)
    assert result.topics == ["science", "history"]  # unknown slug and duplicate dropped
    assert result.entities == [
        {"name": "Tacoma Narrows Bridge", "type": "place"},
        {"name": "Wind tunnel testing", "type": "concept"},
    ]
    assert result.needs_visuals is False and result.visuals_evidence == ""
    assert result.cut_quality_score == 0.95  # (0.9 + clamp(1.4)) / 2

    body = json.loads(requests[0].content)
    schema = body["output_config"]["format"]["schema"]
    assert schema["properties"]["topics"]["items"]["enum"] == ["science", "technology", "history"]
    assert body["output_config"]["effort"] == "low"
    assert body["fallbacks"] == "default"
    prompt = body["messages"][0]["content"]
    assert (
        "science: Science" in prompt and "<after_clip>Now, our next guest.</after_clip>" in prompt
    )


def test_cache_avoids_a_second_call():
    cache = DictCache()
    a, requests = analyzer(lambda r: httpx2.Response(200, json=message(GOOD)), cache)
    first = a.analyze(TEXT, TOPICS)
    second = a.analyze(TEXT, TOPICS)
    assert first == second and len(requests) == 1 and len(cache.store) == 1


def test_needs_visuals_keeps_evidence():
    data = {**GOOD, "needs_visuals": True, "visuals_evidence": "as you can see on this chart"}
    assert clean(data, ["science"]).visuals_evidence == "as you can see on this chart"


@pytest.mark.parametrize(("status", "retryable"), [(429, True), (529, True), (400, False)])
def test_api_errors(status, retryable):
    body = {"type": "error", "error": {"type": "x", "message": "boom"}}
    a, _ = analyzer(lambda r: httpx2.Response(status, json=body))
    with pytest.raises(AnalysisError) as info:
        a.analyze(TEXT, TOPICS)
    assert info.value.retryable is retryable


def test_refusal_and_garbled_output():
    a, _ = analyzer(lambda r: httpx2.Response(200, json=message(None, "refusal")))
    with pytest.raises(AnalysisError) as info:
        a.analyze(TEXT, TOPICS)
    assert not info.value.retryable
    bad = message(None)
    bad["content"] = [{"type": "text", "text": '{"topics": []}'}]
    a, _ = analyzer(lambda r: httpx2.Response(200, json=bad))
    with pytest.raises(AnalysisError) as info:
        a.analyze(TEXT, TOPICS)
    assert info.value.retryable


def test_render_marks_episode_edges():
    text = SegmentText(None, "", "a", "", "b", "")
    out = render(text, TOPICS)
    assert "(episode start)" in out and "(episode end)" in out


def test_db_cache_store(db):
    from contextlib import nullcontext

    store = LLMCacheStore(lambda: nullcontext(db))
    key = store.key({"a": 1})
    assert store.get(key) is None
    store.put(key, "m", {"x": 1})
    store.put(key, "m", {"x": 2})  # first write wins
    assert store.get(key) == {"x": 1}
