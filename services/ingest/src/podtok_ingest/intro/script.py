"""The words of a spoken intro: "[Show]: [topic], [N] minutes."

Claude writes only the topic phrase (from the segment's title, topics and entities); the
show name and length are filled in by code, so the format and the numbers are always
right. Three levels, tried in order until the spoken intro fits in the time limit:

- normal: a topic phrase of up to 6 words;
- strict: up to 3 words;
- minimal: no topic at all ("[Show], [N] minutes.").
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import anthropic

from podtok_ingest.enrich.analysis import LLMCacheStore

PROMPT_VERSION = "intro-v1"  # bump when the prompt changes, to bypass old cache entries
LEVEL_WORDS = {"normal": 6, "strict": 3}
LEVELS = ("normal", "strict", "minimal")
MAX_SHOW_WORDS = 6
# Claude is asked for at most N words; its answer is only cut beyond N + this, so a phrase
# one or two words over isn't chopped mid-thought (the 7 s limit still applies).
WORD_SLACK = 2


class ScriptError(Exception):
    def __init__(self, message: str, *, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class SegmentInfo:
    show_title: str
    title: str | None
    topics: Sequence[str]
    entities: Sequence[dict[str, Any]]
    duration_ms: int


class TopicWriter(Protocol):
    def topic(self, info: SegmentInfo, max_words: int) -> str: ...


def show_name(title: str) -> str:
    """A speakable show name: drop taglines, bracketed parts and symbols.

    "Hidden Brain: A Conversation About Life" -> "Hidden Brain";
    "The Daily | The New York Times" -> "The Daily"; "Huberman Lab (Podcast)" -> "Huberman Lab".
    """
    name = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", title)
    name = re.split(r"\s+[|\-–—]\s+|:\s", name, maxsplit=1)[0]
    # Host credits: "How I Built This with Guy Raz" -> "How I Built This". Only when two or
    # more words remain, so "Conversations with Tyler" and "Coffee with Jesus" stay whole.
    credit = re.match(r"(.+?)\s+(?:with|hosted by|featuring|feat\.|ft\.)\s+.*$", name, re.I)
    if credit and len(credit.group(1).split()) >= 2:
        name = credit.group(1)
    name = re.sub(r"\s+(the\s+)?podcast$", "", name.strip(), flags=re.I)
    name = re.sub(r"[^\w\s'’&.,!?+%$-]", " ", name)  # emoji and other symbols
    name = re.sub(r"\bvs\b\.?", "versus", name, flags=re.I)  # "Science Vs" is said "versus"
    name = " ".join(name.split()).strip(" .,-")
    if not name:
        name = " ".join(title.split()) or "Podcast"
    words = name.split()
    return " ".join(words[:MAX_SHOW_WORDS])


def minutes(duration_ms: int) -> str:
    n = max(1, round(duration_ms / 60_000))
    return "1 minute" if n == 1 else f"{n} minutes"


def tidy_topic(text: str, max_words: int) -> str:
    """One line, no surrounding punctuation or quotes, at most `max_words` words."""
    words = " ".join(text.replace("\n", " ").split()).strip(" \"'“”‘’.,;:!?-").split()
    return " ".join(words[:max_words]).rstrip(",;:-")


def render(show: str, topic: str | None, duration_ms: int) -> str:
    if topic:
        return f"{show}: {topic}, {minutes(duration_ms)}."
    return f"{show}, {minutes(duration_ms)}."


class TitleTopicWriter:
    """No model: the segment title, shortened. Used when ANTHROPIC_API_KEY isn't set."""

    def topic(self, info: SegmentInfo, max_words: int) -> str:
        source = info.title or (info.topics[0].replace("-", " ") if info.topics else "")
        return tidy_topic(source, max_words)


SYSTEM_PROMPT = """\
You write the topic part of short spoken intros for podcast clips in a car listening app. \
A voice reads "<show>: <your topic>, <N> minutes." before each clip, so the topic must be \
quick to say and easy to understand by ear."""

INSTRUCTIONS = """\
Write the topic: a noun phrase of at most {max_words} words saying what this clip is \
about, like "the founding of Airbnb" or "why bridges sway in the wind".

- Don't include the show name, the length, or words like "episode", "clip" or "today".
- Lowercase except proper nouns. No quotes, no ending punctuation.
- Keep names, numbers and years as the title has them; never turn a date into a relative \
one like "this year" or "last week" (the clip may be heard years later).
- Spell things out the way they should be spoken: no symbols, no abbreviations a listener \
wouldn't say aloud, no emoji."""


class ClaudeTopicWriter:
    def __init__(self, client: anthropic.Anthropic, model: str, cache: LLMCacheStore | None):
        self.client = client
        self.model = model
        self.cache = cache

    def topic(self, info: SegmentInfo, max_words: int) -> str:
        entities = ", ".join(e["name"] for e in list(info.entities)[:8])
        prompt = (
            f"<show>{info.show_title}</show>\n"
            f"<clip_title>{info.title or ''}</clip_title>\n"
            f"<clip_topics>{', '.join(info.topics)}</clip_topics>\n"
            f"<clip_entities>{entities}</clip_entities>\n\n"
            + INSTRUCTIONS.format(max_words=max_words)
        )
        key = LLMCacheStore.key(
            {"v": PROMPT_VERSION, "model": self.model, "system": SYSTEM_PROMPT, "prompt": prompt}
        )
        data = self.cache.get(key) if self.cache else None
        if data is None:
            data = self._call(prompt)
            if self.cache:
                self.cache.put(key, self.model, data)
        topic = tidy_topic(data["topic"], max_words + WORD_SLACK)
        if not topic:
            raise ScriptError("Claude returned an empty topic", retryable=False)
        return topic

    def _call(self, prompt: str) -> dict[str, Any]:
        schema = {
            "type": "object",
            "properties": {"topic": {"type": "string"}},
            "required": ["topic"],
            "additionalProperties": False,
        }
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=1024,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}],
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": schema},
                },
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except (anthropic.RateLimitError, anthropic.InternalServerError) as exc:
            raise ScriptError(f"Claude API: {exc}", retryable=True) from exc
        except anthropic.APIStatusError as exc:
            raise ScriptError(
                f"Claude API {exc.status_code}: {exc}", retryable=exc.status_code >= 500
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise ScriptError(f"Claude API connection: {exc}", retryable=True) from exc
        if response.stop_reason == "refusal":
            raise ScriptError("the model declined to write a topic", retryable=False)
        if response.stop_reason == "max_tokens":
            raise ScriptError("Claude response hit max_tokens", retryable=True)
        raw = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(raw)
            str(data["topic"])
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ScriptError(f"unexpected Claude output: {raw[:200]!r}", retryable=True) from exc
        return data


def write_script(writer: TopicWriter, info: SegmentInfo, level: str) -> str:
    show = show_name(info.show_title)
    if level == "minimal":
        return render(show, None, info.duration_ms)
    topic = writer.topic(info, LEVEL_WORDS[level])
    return render(show, topic or None, info.duration_ms)
