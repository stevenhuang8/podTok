"""One Claude call per segment for everything that needs judgment: topics, entities, whether
the audio relies on visuals, and how natural the start and end cuts are.

Topics are slugs from the `topics` table (the taxonomy users pick from in onboarding), so
ranking can match segments to interests directly. Finer-grained subjects go into entities
with type "concept".

Responses are cached in `llm_cache` by a hash of the model and the full request, so a
retry after a later failure (audio download, database write) doesn't pay again.
"""

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import anthropic
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from podtok_core.db import LLMCache

ENTITY_TYPES = ["person", "organization", "place", "work", "product", "event", "concept"]
MAX_TOPICS = 3
MAX_ENTITIES = 12
EXCERPT_WORDS = 100
CUT_WORDS = 50
PROMPT_VERSION = "enrich-v1"  # bump when the prompt changes, to bypass old cache entries


class AnalysisError(Exception):
    def __init__(self, message: str, *, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class SegmentText:
    title: str | None
    before: str  # ~CUT_WORDS words just before the segment (not part of it)
    start: str  # first EXCERPT_WORDS words
    middle: str  # EXCERPT_WORDS words from the middle
    end: str  # last EXCERPT_WORDS words
    after: str  # ~CUT_WORDS words just after the segment (not part of it)


@dataclass(frozen=True)
class Analysis:
    topics: list[str]
    entities: list[dict[str, str]]
    needs_visuals: bool
    visuals_evidence: str
    cut_quality_score: float  # mean of the start and end ratings, 0-1


class Analyzer(Protocol):
    def analyze(self, text: SegmentText, topics: Sequence[tuple[str, str]]) -> Analysis: ...


SYSTEM_PROMPT = """\
You label clips cut from podcast episodes for a listening app. Each clip is played on its \
own, in a feed, often while the listener is driving."""

INSTRUCTIONS = """\
Label this clip:

- `topics`: 1-3 slugs from <topics> that fit the clip's subject, best first.
- `entities`: up to 12 specific people, organizations, places, works (books, films, \
shows, papers), products, events, and key concepts discussed. Skip the hosts' small talk.
- `needs_visuals`: true only if following the clip depends on seeing something the \
listener can't, such as "as you can see on this chart" or a walkthrough of a slide or \
video. Mentioning that something exists visually doesn't count. `visuals_evidence`: \
quote the words that show it, or "" if false.
- `start_quality` and `end_quality`, from 0 to 1: how natural the cut is. 1 means it \
starts like the beginning of a thought, or ends when the thought is finished; 0 means it \
is abrupt or confusing (mid-thought, or cut off before the point is made). The text \
before and after the clip is for judging the cuts only."""


def output_schema(topic_slugs: Sequence[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "topics": {"type": "array", "items": {"type": "string", "enum": list(topic_slugs)}},
            "entities": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "type": {"type": "string", "enum": ENTITY_TYPES},
                    },
                    "required": ["name", "type"],
                    "additionalProperties": False,
                },
            },
            "needs_visuals": {"type": "boolean"},
            "visuals_evidence": {"type": "string"},
            "start_quality": {"type": "number"},
            "end_quality": {"type": "number"},
        },
        "required": [
            "topics",
            "entities",
            "needs_visuals",
            "visuals_evidence",
            "start_quality",
            "end_quality",
        ],
        "additionalProperties": False,
    }


def render(text: SegmentText, topics: Sequence[tuple[str, str]]) -> str:
    topic_lines = "\n".join(f"{slug}: {name}" for slug, name in topics)
    return (
        f"<topics>\n{topic_lines}\n</topics>\n\n"
        f"<clip_title>{text.title or ''}</clip_title>\n\n"
        f"<before_clip>{text.before or '(episode start)'}</before_clip>\n"
        f"<clip_start>{text.start}</clip_start>\n"
        f"<clip_middle>{text.middle}</clip_middle>\n"
        f"<clip_end>{text.end}</clip_end>\n"
        f"<after_clip>{text.after or '(episode end)'}</after_clip>\n\n"
        f"{INSTRUCTIONS}"
    )


def clean(data: dict[str, Any], topic_slugs: Sequence[str]) -> Analysis:
    """Validate and normalise a parsed response (schemas can't express every limit)."""
    allowed = set(topic_slugs)
    topics = list(dict.fromkeys(t for t in data["topics"] if t in allowed))[:MAX_TOPICS]
    entities: list[dict[str, str]] = []
    seen: set[str] = set()
    for e in data["entities"]:
        name = str(e["name"]).strip()
        if name and name.lower() not in seen and e["type"] in ENTITY_TYPES:
            seen.add(name.lower())
            entities.append({"name": name[:200], "type": e["type"]})
    needs_visuals = bool(data["needs_visuals"])

    def unit(x: Any) -> float:
        return min(max(float(x), 0.0), 1.0)

    return Analysis(
        topics=topics,
        entities=entities[:MAX_ENTITIES],
        needs_visuals=needs_visuals,
        visuals_evidence=str(data["visuals_evidence"])[:500] if needs_visuals else "",
        cut_quality_score=round((unit(data["start_quality"]) + unit(data["end_quality"])) / 2, 3),
    )


class LLMCacheStore:
    """Read-through cache in `llm_cache`. `sessions` opens a short transaction per access."""

    def __init__(self, sessions: Callable[[], Any]):
        self.sessions = sessions

    @staticmethod
    def key(request: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()

    def get(self, key: str) -> dict[str, Any] | None:
        with self.sessions() as session:
            return session.scalar(select(LLMCache.response).where(LLMCache.key == key))

    def put(self, key: str, model: str, response: dict[str, Any]) -> None:
        with self.sessions() as session:
            _put(session, key, model, response)


def _put(session: Session, key: str, model: str, response: dict[str, Any]) -> None:
    session.execute(
        insert(LLMCache)
        .values(key=key, model=model, response=response)
        .on_conflict_do_nothing(index_elements=["key"])
    )


class ClaudeAnalyzer:
    def __init__(self, client: anthropic.Anthropic, model: str, cache: LLMCacheStore | None):
        self.client = client
        self.model = model
        self.cache = cache

    def analyze(self, text: SegmentText, topics: Sequence[tuple[str, str]]) -> Analysis:
        slugs = [slug for slug, _ in topics]
        prompt = render(text, topics)
        schema = output_schema(slugs)
        key = LLMCacheStore.key(
            {"v": PROMPT_VERSION, "model": self.model, "system": SYSTEM_PROMPT, "prompt": prompt}
        )
        cached = self.cache.get(key) if self.cache else None
        if cached is not None:
            return clean(cached, slugs)
        data = self._call(prompt, schema)
        if self.cache:
            self.cache.put(key, self.model, data)
        return clean(data, slugs)

    def _call(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=4096,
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
            raise AnalysisError(f"Claude API: {exc}", retryable=True) from exc
        except anthropic.APIStatusError as exc:
            raise AnalysisError(
                f"Claude API {exc.status_code}: {exc}", retryable=exc.status_code >= 500
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise AnalysisError(f"Claude API connection: {exc}", retryable=True) from exc
        if response.stop_reason == "refusal":
            raise AnalysisError("the model declined to label this segment", retryable=False)
        if response.stop_reason == "max_tokens":
            raise AnalysisError("Claude response hit max_tokens", retryable=True)
        raw = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(raw)
            clean(data, [])  # shape check only
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise AnalysisError(f"unexpected Claude output: {raw[:200]!r}", retryable=True) from exc
        return data
