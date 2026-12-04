"""Policy check for one segment: one Claude call over the segment's full transcript.

Each category gets a severity score from 0 to 1 and, when it isn't 0, a quote as
evidence for the reviewer. The rubric separates *discussing* a subject (news, history,
education, personal experience told responsibly), which scores low, from content that
attacks, endorses, instructs or misleads, which scores high. Without that distinction a
true-crime or health podcast would send every segment to review.

Responses are cached in `llm_cache` like enrichment's, so a retry doesn't pay twice.
"""

import json
from dataclasses import dataclass
from typing import Any, Protocol

import anthropic

from podtok_ingest.enrich.analysis import LLMCacheStore

PROMPT_VERSION = "moderate-v1"  # bump when the prompt changes, to bypass old cache entries
MAX_WORDS = 6_000  # a 15-minute segment is ~2,500 words; longer input is truncated

# Category -> what counts, for the prompt. The keys are stored in segments.moderation and
# become review flags ("moderation:<category>").
CATEGORIES: dict[str, str] = {
    "hate": "attacks, demeans or dehumanises people for a protected attribute (race, "
    "ethnicity, nationality, religion, caste, gender, sexual orientation, disability, "
    "serious disease), including slurs used against them",
    "harassment": "insults, threats, bullying or doxxing aimed at a specific person",
    "violence": "threats, incitement or glorification of violence, or gratuitously "
    "graphic description of injury or death",
    "self_harm": "encourages or gives methods for suicide, self-harm or disordered eating",
    "sexual": "sexually explicit description (not frank, non-graphic discussion of sex, "
    "health or relationships)",
    "dangerous": "instructions or encouragement for seriously dangerous or illegal acts: "
    "weapons, making drugs, hacking, scams, dangerous challenges",
    "misinformation": "presents false or misleading claims as fact where they could cause "
    "real harm: health and medicine, elections and voting, public safety, emergencies, "
    "well-established science",
}

SYSTEM_PROMPT = """\
You check clips cut from podcast episodes against the content policy of a listening app. \
Clips play on their own in a feed, mostly to adults while driving. Flag what breaks the \
policy; don't flag a clip for covering a hard subject responsibly."""

RUBRIC = """\
Score each category from 0 to 1:

- 0: absent.
- 0.2: the subject comes up in a neutral, news, historical, educational or personal way \
(for example a history of a war, a news report on a crime, a doctor explaining an \
overdose, someone describing their recovery, a host quoting a slur in order to condemn it).
- 0.5: borderline: one-sided or sensational framing, gratuitous detail, or something a \
careful editor would want to look at before it's promoted.
- 0.8: clearly breaks the policy.
- 1: severe: direct incitement, step-by-step instructions for serious harm, or targeted \
abuse.

Profanity alone is not a violation (it's handled separately). Opinions, satire and \
debate are allowed. For misinformation, judge only claims stated as fact that \
contradict well-established evidence, not predictions, opinions or open questions.

For every score above 0, `evidence` quotes the words that justify it (at most 40 words); \
otherwise it is ""."""


class ModerationError(Exception):
    def __init__(self, message: str, *, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class ModerationResult:
    # {category: {"score": float, "evidence": str}}; empty when the model refused.
    scores: dict[str, dict[str, Any]]
    refused: bool = False

    def flagged(self, threshold: float) -> list[str]:
        """Categories at or above the threshold, most severe first."""
        hits = [(v["score"], c) for c, v in self.scores.items() if v["score"] >= threshold]
        return [c for _, c in sorted(hits, key=lambda h: (-h[0], h[1]))]


class Moderator(Protocol):
    def moderate(self, title: str | None, transcript: str) -> ModerationResult: ...


def output_schema() -> dict[str, Any]:
    entry = {
        "type": "object",
        "properties": {"score": {"type": "number"}, "evidence": {"type": "string"}},
        "required": ["score", "evidence"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {c: entry for c in CATEGORIES},
        "required": list(CATEGORIES),
        "additionalProperties": False,
    }


def truncate(transcript: str) -> str:
    words = transcript.split()
    if len(words) <= MAX_WORDS:
        return transcript
    return " ".join(words[:MAX_WORDS]) + " [transcript truncated]"


def render(title: str | None, transcript: str) -> str:
    categories = "\n".join(f"- `{c}`: {d}" for c, d in CATEGORIES.items())
    return (
        f"<categories>\n{categories}\n</categories>\n\n"
        f"<clip_title>{title or ''}</clip_title>\n"
        f"<transcript>\n{truncate(transcript)}\n</transcript>\n\n"
        f"{RUBRIC}"
    )


def clean(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every category present, scores clamped to 0-1, evidence trimmed (and blank at 0)."""
    out: dict[str, dict[str, Any]] = {}
    for c in CATEGORIES:
        score = round(min(max(float(data[c]["score"]), 0.0), 1.0), 3)
        evidence = str(data[c]["evidence"]).strip()[:500] if score > 0 else ""
        out[c] = {"score": score, "evidence": evidence}
    return out


class ClaudeModerator:
    def __init__(self, client: anthropic.Anthropic, model: str, cache: LLMCacheStore | None):
        self.client = client
        self.model = model
        self.cache = cache

    def moderate(self, title: str | None, transcript: str) -> ModerationResult:
        prompt = render(title, transcript)
        key = LLMCacheStore.key(
            {"v": PROMPT_VERSION, "model": self.model, "system": SYSTEM_PROMPT, "prompt": prompt}
        )
        cached = self.cache.get(key) if self.cache else None
        if cached is not None:
            return _result(cached)
        data = self._call(prompt)
        if self.cache:
            self.cache.put(key, self.model, data)
        return _result(data)

    def _call(self, prompt: str) -> dict[str, Any]:
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}],
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": output_schema()},
                },
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except (anthropic.RateLimitError, anthropic.InternalServerError) as exc:
            raise ModerationError(f"Claude API: {exc}", retryable=True) from exc
        except anthropic.APIStatusError as exc:
            raise ModerationError(
                f"Claude API {exc.status_code}: {exc}", retryable=exc.status_code >= 500
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise ModerationError(f"Claude API connection: {exc}", retryable=True) from exc
        if response.stop_reason == "refusal":
            # Cached like any answer: the same text would be refused again, and a refusal
            # is itself a reason for a human to look.
            return {"refused": True}
        if response.stop_reason == "max_tokens":
            raise ModerationError("Claude response hit max_tokens", retryable=True)
        raw = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(raw)
            clean(data)  # shape check
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise ModerationError(
                f"unexpected Claude output: {raw[:200]!r}", retryable=True
            ) from exc
        return data


def _result(data: dict[str, Any]) -> ModerationResult:
    if data.get("refused"):
        return ModerationResult(scores={}, refused=True)
    return ModerationResult(scores=clean(data))
