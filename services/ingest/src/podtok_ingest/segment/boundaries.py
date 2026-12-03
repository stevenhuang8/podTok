"""Find topic shifts and choose where to cut.

1. Every sentence start is a possible boundary. Its similarity is the cosine between the
   mean embedding of the WINDOW_MS of speech before it and the WINDOW_MS after it.
2. Its score is a TextTiling depth score (how far similarity dips below the nearest peaks
   on each side) plus a bonus for a long pause. Depth is relative to the episode, so a
   chatty two-host show and a scripted monologue are scored on their own baseline rather
   than against one absolute threshold.
3. `choose_cuts` picks the boundaries with dynamic programming: every kept segment is
   3-15 minutes and starts at a clean sentence start. It maximises boundary scores, minus
   a cost per segment and a length prior around TARGET_MS. Stretches that can't form a
   valid segment (a 2-minute episode, a short tail) are dropped at a cost per minute.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from podtok_ingest.segment.sentences import Sentence

WINDOW_MS = 30_000
PEAK_SEARCH_MS = 60_000
LONG_PAUSE_MS = 2_000

MIN_MS = 180_000
MAX_MS = 900_000
TARGET_MS = 360_000  # ~6 min: 8-12 segments in a 60-minute episode


@dataclass(frozen=True)
class CutParams:
    min_ms: int = MIN_MS
    max_ms: int = MAX_MS
    target_ms: int = TARGET_MS
    segment_cost: float = 0.3  # a boundary must score above this to be worth a cut
    length_weight: float = 0.5  # weight of the log-length prior around target_ms
    drop_cost_per_min: float = 1.0  # cost of leaving audio out of every segment
    episode_start_score: float = 0.5  # the episode start is a natural (not perfect) start


DEFAULT_PARAMS = CutParams()


@dataclass(frozen=True)
class PlannedCut:
    start: int  # sentence index (inclusive)
    end: int  # sentence index (exclusive)
    start_ms: int
    end_ms: int
    boundary_score: float

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


def window_similarities(
    sentences: Sequence[Sentence], embeddings: np.ndarray, window_ms: int = WINDOW_MS
) -> np.ndarray:
    """sims[i] = similarity across the boundary before sentence i (sims[0] = 1)."""
    n = len(sentences)
    sims = np.ones(n, dtype=np.float32)
    starts = [s.start_ms for s in sentences]
    ends = [s.end_ms for s in sentences]
    lo = 0  # first sentence inside the left window
    hi = 0  # one past the last sentence inside the right window
    for i in range(1, n):
        t = starts[i]
        while lo < i - 1 and ends[lo] <= t - window_ms:
            lo += 1
        hi = max(hi, i + 1)
        while hi < n and starts[hi] < t + window_ms:
            hi += 1
        left = embeddings[lo:i].mean(axis=0)
        right = embeddings[i:hi].mean(axis=0)
        denom = float(np.linalg.norm(left) * np.linalg.norm(right))
        sims[i] = float(left @ right) / denom if denom else 0.0
    return sims


def boundary_scores(
    sentences: Sequence[Sentence], sims: np.ndarray, peak_search_ms: int = PEAK_SEARCH_MS
) -> np.ndarray:
    """TextTiling depth of each similarity dip, plus up to 0.15 for a pause before it."""
    n = len(sentences)
    scores = np.zeros(n, dtype=np.float32)
    for i in range(1, n):
        t = sentences[i].start_ms
        left_peak = sims[i]
        j = i - 1
        while j >= 1 and sentences[j].start_ms >= t - peak_search_ms:
            left_peak = max(left_peak, sims[j])
            j -= 1
        right_peak = sims[i]
        j = i + 1
        while j < n and sentences[j].start_ms <= t + peak_search_ms:
            right_peak = max(right_peak, sims[j])
            j += 1
        depth = (left_peak - sims[i]) + (right_peak - sims[i])
        pause = min(sentences[i].pause_before_ms, LONG_PAUSE_MS) / LONG_PAUSE_MS
        scores[i] = depth + 0.15 * pause
    return scores


def choose_cuts(
    sentences: Sequence[Sentence], scores: Sequence[float], params: CutParams = DEFAULT_PARAMS
) -> list[PlannedCut]:
    n = len(sentences)
    if n == 0:
        return []
    allowed = [i == 0 or sentences[i].clean_start for i in range(n)] + [True]

    def start_value(i: int) -> float:
        return params.episode_start_score if i == 0 else float(scores[i])

    def length_prior(ms: int) -> float:
        return -params.length_weight * math.log(ms / params.target_ms) ** 2

    neg = -math.inf
    best = [neg] * (n + 1)
    back: list[tuple[int, bool] | None] = [None] * (n + 1)  # (previous position, kept?)
    best[0] = 0.0
    for p in range(1, n + 1):
        if not allowed[p]:
            continue
        end_ms = sentences[p - 1].end_ms
        for q in range(p - 1, -1, -1):
            if not allowed[q] or best[q] == neg:
                if end_ms - sentences[q].start_ms > params.max_ms:
                    break
                continue
            duration = end_ms - sentences[q].start_ms
            if duration > params.max_ms:
                break
            # Drop [q, p): leave it out of every segment.
            dropped = best[q] - params.drop_cost_per_min * duration / 60_000
            if dropped > best[p]:
                best[p], back[p] = dropped, (q, False)
            if duration >= params.min_ms:
                kept = best[q] + start_value(q) - params.segment_cost + length_prior(duration)
                if kept > best[p]:
                    best[p], back[p] = kept, (q, True)
        if best[p] == neg and back[p] is None:
            # Nothing within max_ms reaches here (a single stretch longer than max_ms
            # with no clean start): drop from the nearest reachable position.
            q = max(i for i in range(p) if best[i] != neg)
            duration = end_ms - sentences[q].start_ms
            best[p], back[p] = best[q] - params.drop_cost_per_min * duration / 60_000, (q, False)

    cuts: list[PlannedCut] = []
    p = n
    while p > 0:
        step = back[p]
        assert step is not None
        q, kept = step
        if kept:
            cuts.append(
                PlannedCut(
                    start=q,
                    end=p,
                    start_ms=sentences[q].start_ms,
                    end_ms=sentences[p - 1].end_ms,
                    boundary_score=start_value(q),
                )
            )
        p = q
    cuts.reverse()
    return cuts
