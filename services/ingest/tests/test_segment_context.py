import json

import anthropic
import httpx2
import pytest

from podtok_ingest.segment.context import (
    OUTPUT_SCHEMA,
    ClaudeContextChecker,
    ContextCheckError,
    HeuristicContextChecker,
    Opening,
    fallback_title,
    render_opening,
)

OPENING = Opening(
    before=["We talked about the Golden Gate earlier."],
    sentences=[
        "And that's why it held up.",
        "cables carry the load",  # not a clean start
        "Suspension bridges hang the deck from two main cables.",
    ],
    allowed=[True, False, True],
    preview="Each cable is spun from thousands of wires...",
)


def message(payload, stop_reason="end_turn"):
    content = [{"type": "text", "text": json.dumps(payload)}] if payload is not None else []
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


def checker(handler):
    requests = []

    def record(request):
        requests.append(request)
        return handler(request)

    client = anthropic.Anthropic(
        api_key="sk-test",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(record)),
    )
    return ClaudeContextChecker(client, "claude-opus-5-5"), requests


def test_claude_request_and_parse():
    payload = {
        "start_sentence": 2,
        "reason": "Sentence 0 refers back.",
        "title": "How cables hold up suspension bridges",
    }
    stt, requests = checker(lambda r: httpx2.Response(200, json=message(payload)))
    result = stt.check(OPENING)
    assert result.start_offset == 2
    assert result.title == "How cables hold up suspension bridges"

    (req,) = requests
    body = json.loads(req.content)
    assert body["model"] == "claude-opus-5-5"
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": OUTPUT_SCHEMA}
    assert body["output_config"]["effort"] == "low"
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in req.headers["anthropic-beta"]
    prompt = body["messages"][0]["content"]
    assert "We talked about the Golden Gate earlier." in prompt
    assert "2. Suspension bridges hang the deck from two main cables.  (may start here)" in prompt
    assert "1. cables carry the load\n" in prompt  # not marked as a possible start


def test_claude_disallowed_start_moves_to_next_allowed():
    payload = {"start_sentence": 1, "reason": "", "title": "Bridges"}
    stt, _ = checker(lambda r: httpx2.Response(200, json=message(payload)))
    assert stt.check(OPENING).start_offset == 2


def test_claude_null_rejects():
    payload = {"start_sentence": None, "reason": "All refer back.", "title": "x"}
    stt, _ = checker(lambda r: httpx2.Response(200, json=message(payload)))
    result = stt.check(OPENING)
    assert result.start_offset is None and result.reason == "All refer back."


def test_claude_refusal_rejects_the_segment():
    stt, _ = checker(lambda r: httpx2.Response(200, json=message(None, "refusal")))
    assert stt.check(OPENING).start_offset is None


def test_claude_long_title_is_trimmed():
    payload = {"start_sentence": 0, "reason": "", "title": "word " * 40}
    stt, _ = checker(lambda r: httpx2.Response(200, json=message(payload)))
    assert len(stt.check(OPENING).title) <= 80


@pytest.mark.parametrize(
    ("status", "retryable"), [(429, True), (529, True), (500, True), (400, False), (401, False)]
)
def test_claude_api_errors(status, retryable):
    body = {"type": "error", "error": {"type": "x", "message": "boom"}}
    stt, _ = checker(lambda r: httpx2.Response(status, json=body))
    with pytest.raises(ContextCheckError) as info:
        stt.check(OPENING)
    assert info.value.retryable is retryable


def test_claude_garbled_output_is_retryable():
    bad = message(None)
    bad["content"] = [{"type": "text", "text": "not json"}]
    stt, _ = checker(lambda r: httpx2.Response(200, json=bad))
    with pytest.raises(ContextCheckError) as info:
        stt.check(OPENING)
    assert info.value.retryable


def test_render_opening_at_episode_start():
    text = render_opening(Opening([], ["Welcome."], [True], ""))
    assert "(the episode starts here)" in text


@pytest.mark.parametrize(
    ("sentences", "expected"),
    [
        (["Welcome back to the show.", "x"], 0),
        (["As I said, it's complicated.", "Bridges are old."], 1),
        (["And that changed everything.", "Bees make honey."], 1),
        (["Going back to your question.", "That one too.", "So what is a hive?"], 2),
        (["Like we said before the break.", "They did it."], None),
        (["This is a story about bees."], 0),
    ],
)
def test_heuristic(sentences, expected):
    opening = Opening([], sentences, [True] * len(sentences), "")
    assert HeuristicContextChecker().check(opening).start_offset == expected


def test_fallback_title():
    assert fallback_title("Short one.") == "Short one."
    long = fallback_title("word " * 50)
    assert len(long) <= 80 and long.endswith("…")
