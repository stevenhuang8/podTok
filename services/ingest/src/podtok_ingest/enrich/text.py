"""Features computed from a segment's transcript words: excerpt, pace, explicit language,
and the segment embedding."""

import re
from collections.abc import Sequence
from typing import Any

import numpy as np

from podtok_ingest.embeddings import Embedder
from podtok_ingest.segment.sentences import build_sentences

Words = Sequence[dict[str, Any]]

# Strong profanity only (what podcast directories mean by "explicit"); mild words such as
# "damn" or "hell" don't count. Matched on whole words, case-insensitively.
_EXPLICIT = re.compile(
    r"\b(fuck\w*|motherfuck\w*|shit(s|ty|tier|tiest|ting|ted|head\w*|show\w*|load\w*)?"
    r"|bullshit\w*|horseshit|cunt\w*|bitch\w*|asshole\w*|dickhead\w*"
    r"|cocksucker\w*|twat\w*|wank\w*|pussy|pussies|nigg\w*|fag|fags|faggot\w*|retard|retards"
    r"|slut\w*|whore\w*)\b",
    re.IGNORECASE,
)


def excerpt(words: Words, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    """Words whose midpoint falls inside [start_ms, end_ms)."""
    return [w for w in words if start_ms <= (w["start_ms"] + w["end_ms"]) / 2 < end_ms]


def join(words: Words) -> str:
    return " ".join(w["word"] for w in words)


def pace_wpm(words: Words, duration_ms: int) -> int | None:
    if duration_ms <= 0:
        return None
    return round(len(words) / (duration_ms / 60_000))


def explicit_terms(text: str) -> list[str]:
    return sorted({m.group(0).lower() for m in _EXPLICIT.finditer(text)})


def segment_embedding(words: Words, embedder: Embedder) -> list[float] | None:
    """Mean of the segment's sentence embeddings, L2-normalised (same model as segmentation)."""
    sentences = [s.text for s in build_sentences(words)]
    if not sentences:
        return None
    mean = embedder.embed(sentences).mean(axis=0)
    norm = float(np.linalg.norm(mean))
    return (mean / norm).tolist() if norm else None
