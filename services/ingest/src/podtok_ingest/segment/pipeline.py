"""Transcript words -> standalone segments. No database access: the worker and the dry-run
CLI both call `segment_words`."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from podtok_ingest.embeddings import Embedder
from podtok_ingest.segment.boundaries import (
    DEFAULT_PARAMS,
    CutParams,
    PlannedCut,
    boundary_scores,
    choose_cuts,
    window_similarities,
)
from podtok_ingest.segment.context import (
    OPENING_SENTENCES,
    ContextChecker,
    Opening,
    fallback_title,
)
from podtok_ingest.segment.sentences import Sentence, build_sentences

log = logging.getLogger(__name__)

PREVIEW_WORDS = 250
BEFORE_SENTENCES = 2


@dataclass(frozen=True)
class SegmentDraft:
    start_ms: int
    end_ms: int
    title: str
    boundary_score: float
    shifted_by: int  # opening sentences skipped by the context check

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


@dataclass(frozen=True)
class Rejection:
    start_ms: int
    end_ms: int
    reason: str


@dataclass
class SegmentationResult:
    sentences: int
    segments: list[SegmentDraft] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)


def _opening(sentences: Sequence[Sentence], cut: PlannedCut) -> Opening:
    opening = sentences[cut.start : min(cut.start + OPENING_SENTENCES, cut.end)]
    preview_words: list[str] = []
    for s in sentences[cut.start + len(opening) : cut.end]:
        preview_words.extend(s.text.split())
        if len(preview_words) >= PREVIEW_WORDS:
            break
    return Opening(
        before=[s.text for s in sentences[max(0, cut.start - BEFORE_SENTENCES) : cut.start]],
        sentences=[s.text for s in opening],
        allowed=[i == 0 or s.clean_start for i, s in enumerate(opening)],
        preview=" ".join(preview_words[:PREVIEW_WORDS]),
    )


def segment_words(
    words: Sequence[dict[str, Any]],
    embedder: Embedder,
    checker: ContextChecker,
    params: CutParams = DEFAULT_PARAMS,
) -> SegmentationResult:
    sentences = build_sentences(words)
    result = SegmentationResult(sentences=len(sentences))
    if not sentences or sentences[-1].end_ms - sentences[0].start_ms < params.min_ms:
        return result
    embeddings = embedder.embed([s.text for s in sentences])
    scores = boundary_scores(sentences, window_similarities(sentences, embeddings))
    for cut in choose_cuts(sentences, scores, params):
        # Cuts land on clean sentence starts by construction; double-check before asking.
        if cut.start > 0 and not sentences[cut.start].clean_start:
            result.rejected.append(Rejection(cut.start_ms, cut.end_ms, "starts mid-sentence"))
            continue
        check = checker.check(_opening(sentences, cut))
        if check.start_offset is None:
            result.rejected.append(Rejection(cut.start_ms, cut.end_ms, check.reason))
            continue
        start = sentences[cut.start + check.start_offset].start_ms
        if cut.end_ms - start < params.min_ms:
            result.rejected.append(
                Rejection(start, cut.end_ms, f"too short after moving the start ({check.reason})")
            )
            continue
        title = check.title or fallback_title(sentences[cut.start + check.start_offset].text)
        result.segments.append(
            SegmentDraft(
                start_ms=start,
                end_ms=cut.end_ms,
                title=title,
                boundary_score=cut.boundary_score,
                shifted_by=check.start_offset,
            )
        )
    return result
