"""Does a candidate segment's opening depend on what came before it? Also: its title.

One call per candidate segment. The checker sees up to OPENING_SENTENCES numbered opening
sentences and returns the earliest one a clip could start at (moving the start a sentence
or two forward often rescues a segment), or None to reject the segment.

- ClaudeContextChecker: the real check (structured JSON output).
- HeuristicContextChecker: a phrase list, for running without an API key. Cruder: it can
  only spot explicit back-references ("as I said", "going back to"), not dangling pronouns.
"""

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import anthropic

log = logging.getLogger(__name__)

OPENING_SENTENCES = 3
TITLE_MAX_CHARS = 80


@dataclass(frozen=True)
class Opening:
    before: Sequence[str]  # the sentences just before the cut (the listener won't hear them)
    sentences: Sequence[str]  # candidate opening sentences, in order
    allowed: Sequence[bool]  # may the clip start at sentences[i]? (clean sentence start)
    preview: str  # more of the segment after the opening, for the title


@dataclass(frozen=True)
class StartCheck:
    start_offset: int | None  # index into Opening.sentences, or None: reject the segment
    reason: str
    title: str | None


class ContextCheckError(Exception):
    def __init__(self, message: str, *, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


class ContextChecker(Protocol):
    name: str

    def check(self, opening: Opening) -> StartCheck: ...


def first_allowed_at_or_after(opening: Opening, index: int | None) -> int | None:
    if index is None:
        return None
    for i in range(max(index, 0), len(opening.sentences)):
        if opening.allowed[i]:
            return i
    return None


def fallback_title(text: str) -> str:
    text = text.strip()
    if len(text) <= TITLE_MAX_CHARS:
        return text
    cut = text[: TITLE_MAX_CHARS - 1].rsplit(" ", 1)[0]
    return cut.rstrip(",;:") + "…"


# --- Claude ----------------------------------------------------------------------------

SYSTEM_PROMPT = """\
You review the openings of clips cut from podcast episodes. Each clip is played on its own \
in a feed, to a listener who has not heard the rest of the episode."""

INSTRUCTIONS = """\
Decide where this clip can start so the listener is not lost. A start does not work if \
the opening refers back to something only said earlier: "as I said", "going back to \
that", "this" or "that" or "he"/"she"/"they" whose meaning was only established before \
the clip, or an answer to a question the listener didn't hear. Opening with "So" or \
"And" is fine if what follows stands on its own. Only start at a sentence marked \
(may start here).

Give `start_sentence` as the number of the earliest opening sentence that works, or null \
if none of them does. Give `reason` in one short sentence.

Also write `title`: what the clip is about, at most 60 characters, specific and plain, \
no clickbait, no quotation marks, no show or episode name."""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "start_sentence": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "reason": {"type": "string"},
        "title": {"type": "string"},
    },
    "required": ["start_sentence", "reason", "title"],
    "additionalProperties": False,
}


def render_opening(opening: Opening) -> str:
    before = " ".join(opening.before) or "(the episode starts here)"
    numbered = "\n".join(
        f"{i}. {s}" + ("  (may start here)" if ok else "")
        for i, (s, ok) in enumerate(zip(opening.sentences, opening.allowed, strict=True))
    )
    return (
        f"<before_clip>\n{before}\n</before_clip>\n\n"
        f"<opening_sentences>\n{numbered}\n</opening_sentences>\n\n"
        f"<rest_of_clip_preview>\n{opening.preview}\n</rest_of_clip_preview>\n\n"
        f"{INSTRUCTIONS}"
    )


class ClaudeContextChecker:
    name = "claude"

    def __init__(self, client: anthropic.Anthropic, model: str):
        self.client = client
        self.model = model

    def check(self, opening: Opening) -> StartCheck:
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": render_opening(opening)}],
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
                },
                # On a policy decline, the API re-runs the request on a fallback model.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except (anthropic.RateLimitError, anthropic.InternalServerError) as exc:
            raise ContextCheckError(f"Claude API: {exc}", retryable=True) from exc
        except anthropic.APIStatusError as exc:
            raise ContextCheckError(
                f"Claude API {exc.status_code}: {exc}", retryable=exc.status_code >= 500
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise ContextCheckError(f"Claude API connection: {exc}", retryable=True) from exc

        if response.stop_reason == "refusal":
            # Treat as "can't vouch for this opening": reject the segment, keep going.
            return StartCheck(None, "the model declined to review this excerpt", None)
        if response.stop_reason == "max_tokens":
            raise ContextCheckError("Claude response hit max_tokens", retryable=True)
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(text)
            start = data["start_sentence"]
            reason = str(data["reason"])
            title = str(data["title"]).strip() or None
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ContextCheckError(
                f"unexpected Claude output: {text[:200]!r}", retryable=True
            ) from exc
        if start is not None and not isinstance(start, int):
            start = None
        return StartCheck(
            first_allowed_at_or_after(opening, start),
            reason,
            fallback_title(title) if title else None,
        )


# --- heuristic -------------------------------------------------------------------------

_BACK_REFERENCE = re.compile(
    r"\b(as (i|we|you) (said|mentioned|were saying|discussed)|like (i|we) said"
    r"|going back to|back to (that|what)|to your (point|question)|that's (a )?(great|good) "
    r"(point|question)|as mentioned|earlier|before the break|you (just )?(said|mentioned))\b",
    re.IGNORECASE,
)
_DANGLING_START = re.compile(
    r"^(and |but |so |or )?(that|this|those|these|it|he|she|they|him|her|them)\b(?! is a )",
    re.IGNORECASE,
)


class HeuristicContextChecker:
    name = "heuristic"

    def check(self, opening: Opening) -> StartCheck:
        for i, sentence in enumerate(opening.sentences):
            if not opening.allowed[i]:
                continue
            if _BACK_REFERENCE.search(sentence) or _DANGLING_START.search(sentence.strip()):
                continue
            return StartCheck(i, "no back-reference found", fallback_title(sentence))
        return StartCheck(None, "every opening sentence refers back to earlier context", None)


def get_checker(kind: str | None = None) -> ContextChecker:
    """`claude` (needs ANTHROPIC_API_KEY) or `heuristic`. Default: claude if a key is set."""
    from podtok_core import get_settings

    settings = get_settings()
    if kind is None:
        kind = "claude" if settings.anthropic_api_key else "heuristic"
        if kind == "heuristic":
            log.warning("ANTHROPIC_API_KEY not set: using the phrase-list context check")
    if kind == "claude":
        if not settings.anthropic_api_key:
            raise ValueError("the claude context check needs ANTHROPIC_API_KEY")
        client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        return ClaudeContextChecker(client, settings.segmentation_model)
    if kind == "heuristic":
        return HeuristicContextChecker()
    raise ValueError(f"unknown context checker {kind!r}; choose claude or heuristic")
