import json

import anthropic
import httpx2
import pytest

from podtok_ingest.intro.script import (
    ClaudeTopicWriter,
    ScriptError,
    SegmentInfo,
    TitleTopicWriter,
    minutes,
    render,
    show_name,
    tidy_topic,
    write_script,
)

INFO = SegmentInfo(
    show_title="How I Built This with Guy Raz",
    title="How Airbnb's founders sold cereal to survive",
    topics=["business", "technology"],
    entities=[
        {"name": "Airbnb", "type": "organization"},
        {"name": "Brian Chesky", "type": "person"},
    ],
    duration_ms=8 * 60_000 + 10_000,
)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Hidden Brain: A Conversation About Life's Unseen Patterns", "Hidden Brain"),
        ("The Daily | The New York Times", "The Daily"),
        ("Huberman Lab (Podcast)", "Huberman Lab"),
        ("Planet Money - NPR", "Planet Money"),
        ("🎙️ Science Vs 🔬", "Science versus"),
        ("Hardcore History", "Hardcore History"),
        ("How I Built This with Guy Raz", "How I Built This"),
        ("Conan O'Brien Needs A Friend Podcast", "Conan O'Brien Needs A Friend"),
        ("Pod Save America hosted by Crooked Media", "Pod Save America"),
        ("Conversations with Tyler", "Conversations with Tyler"),
        ("Coffee with Jesus", "Coffee with Jesus"),
        (
            "Bob's Burgers & Fries Weekly Cast For People Who Like Food",
            "Bob's Burgers & Fries Weekly Cast",
        ),
        ("99% Invisible", "99% Invisible"),
        ("((()))", "((()))"),
    ],
)
def test_show_name(title, expected):
    assert show_name(title) == expected


@pytest.mark.parametrize(
    ("ms", "text"),
    [(10_000, "1 minute"), (89_000, "1 minute"), (91_000, "2 minutes"), (490_000, "8 minutes")],
)
def test_minutes(ms, text):
    assert minutes(ms) == text


def test_tidy_and_render():
    assert tidy_topic('  "The founding of Airbnb."\n', 6) == "The founding of Airbnb"
    assert tidy_topic("one two three four five six seven", 3) == "one two three"
    assert tidy_topic("a, b, c, d", 2) == "a, b"
    assert render("Planet Money", "the price of eggs", 360_000) == (
        "Planet Money: the price of eggs, 6 minutes."
    )
    assert render("Planet Money", None, 60_000) == "Planet Money, 1 minute."


def test_title_writer_and_levels():
    writer = TitleTopicWriter()
    assert write_script(writer, INFO, "normal") == (
        "How I Built This: How Airbnb's founders sold cereal to, 8 minutes."
    )
    assert write_script(writer, INFO, "strict") == (
        "How I Built This: How Airbnb's founders, 8 minutes."
    )
    assert write_script(writer, INFO, "minimal") == "How I Built This, 8 minutes."
    untitled = SegmentInfo("Show", None, ["true-crime"], [], 60_000)
    assert write_script(writer, untitled, "normal") == "Show: true crime, 1 minute."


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


def claude(handler, cache=None):
    requests = []

    def record(request):
        requests.append(request)
        return handler(request)

    client = anthropic.Anthropic(
        api_key="sk-test",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(record)),
    )
    return ClaudeTopicWriter(client, "claude-opus-5-5", cache), requests


def test_claude_writer_request_and_cache():
    cache = DictCache()
    writer, requests = claude(
        lambda r: httpx2.Response(200, json=message({"topic": "the founding of Airbnb."})), cache
    )
    assert write_script(writer, INFO, "normal") == (
        "How I Built This: the founding of Airbnb, 8 minutes."
    )
    assert writer.topic(INFO, 6) == "the founding of Airbnb" and len(requests) == 1
    body = json.loads(requests[0].content)
    prompt = body["messages"][0]["content"]
    assert "at most 6 words" in prompt and "Brian Chesky" in prompt
    assert "How Airbnb's founders sold cereal" in prompt
    assert body["output_config"]["effort"] == "low"
    # A stricter level is a different prompt, so a different cache entry.
    writer.topic(INFO, 3)
    assert (
        len(requests) == 2
        and "at most 3 words" in json.loads(requests[1].content)["messages"][0]["content"]
    )


def test_claude_writer_enforces_the_word_limit():
    writer, _ = claude(
        lambda r: httpx2.Response(
            200, json=message({"topic": "a very long topic phrase that goes on"})
        )
    )
    assert writer.topic(INFO, 3) == "a very long topic phrase"  # 3 words + 2 of slack


@pytest.mark.parametrize(
    ("response", "retryable"),
    [
        (
            httpx2.Response(429, json={"type": "error", "error": {"type": "x", "message": "m"}}),
            True,
        ),
        (
            httpx2.Response(400, json={"type": "error", "error": {"type": "x", "message": "m"}}),
            False,
        ),
        (httpx2.Response(200, json=message(None, "refusal")), False),
        (httpx2.Response(200, json=message({"topic": "  ...  "})), False),
        (httpx2.Response(200, json=message({"nope": 1})), True),
    ],
)
def test_claude_writer_errors(response, retryable):
    writer, _ = claude(lambda r: response)
    with pytest.raises(ScriptError) as info:
        writer.topic(INFO, 6)
    assert info.value.retryable is retryable
