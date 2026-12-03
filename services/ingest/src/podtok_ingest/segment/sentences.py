"""Rebuild sentences from transcript words.

Sentences end at terminal punctuation (both STT backends punctuate). A sentence that runs
past MAX_WORDS without punctuation is also broken at the next pause over PAUSE_MS, so
unpunctuated stretches don't become one giant sentence. Those breaks are not clean
sentence starts, so segmentation never cuts there.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

PAUSE_MS = 500
MAX_WORDS = 60

_TERMINAL = re.compile(r"[.?!…][\"')\]”’]*$")
_ABBREVIATIONS = {
    "mr.", "mrs.", "ms.", "dr.", "prof.", "st.", "vs.", "etc.", "e.g.", "i.e.",
    "jr.", "sr.", "inc.", "co.", "u.s.", "u.k.", "no.", "approx.",
}  # fmt: skip


@dataclass(frozen=True)
class Sentence:
    text: str
    start_ms: int
    end_ms: int
    speaker: str | None
    # True if a listener would hear this as the beginning of a sentence: it follows
    # terminal punctuation (or a change of speaker) rather than a forced pause break.
    clean_start: bool
    pause_before_ms: int  # silence between the previous sentence and this one
    word_count: int


def ends_sentence(word: str) -> bool:
    return bool(_TERMINAL.search(word)) and word.lower() not in _ABBREVIATIONS


def build_sentences(
    words: Sequence[dict[str, Any]], *, pause_ms: int = PAUSE_MS, max_words: int = MAX_WORDS
) -> list[Sentence]:
    sentences: list[Sentence] = []
    current: list[dict[str, Any]] = []
    clean = True  # does `current` start cleanly?

    def flush(next_clean: bool) -> None:
        nonlocal current, clean
        if current:
            prev_end = sentences[-1].end_ms if sentences else current[0]["start_ms"]
            sentences.append(
                Sentence(
                    text=" ".join(w["word"] for w in current),
                    start_ms=int(current[0]["start_ms"]),
                    end_ms=int(current[-1]["end_ms"]),
                    speaker=current[0].get("speaker"),
                    clean_start=clean,
                    pause_before_ms=max(0, int(current[0]["start_ms"]) - prev_end),
                    word_count=len(current),
                )
            )
        current, clean = [], next_clean

    for w in words:
        if not w["word"].strip():
            continue
        if current:
            prev = current[-1]
            if w.get("speaker") != prev.get("speaker"):
                # New speaker: a fresh sentence. Clean if they start with a capital.
                flush(next_clean=w["word"][:1].isupper() or w["word"][:1].isdigit())
            elif len(current) >= max_words and w["start_ms"] - prev["end_ms"] > pause_ms:
                flush(next_clean=False)
        current.append(w)
        if ends_sentence(w["word"]):
            flush(next_clean=True)
    flush(next_clean=True)
    return sentences
