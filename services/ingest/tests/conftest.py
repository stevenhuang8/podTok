"""Synthetic transcripts for segmentation tests.

`episode_words(topics)` builds a transcript from (topic, minutes) pairs: punctuated
sentences of topic words, ~4 s each with short gaps. `topic_embedder` embeds a sentence
as a unit vector by topic (plus a little deterministic noise), so topic shifts are
exactly where the test put them.
"""

import zlib

import numpy as np
import pytest

from podtok_ingest.embeddings import normalize_rows

SENTENCE_MS = 4_000
GAP_MS = 300
WORDS_PER_SENTENCE = 8
TOPIC_VOCAB = {
    "bridges": "steel cable span load truss river engineers arch",
    "bees": "hive honey pollen queen colony flowers wax swarm",
    "jazz": "saxophone chord improvisation band swing tempo solo bass",
    "taxes": "income deduction filing refund audit bracket credit return",
    "space": "rocket orbit moon launch crew station gravity thrust",
    "cooking": "pan butter garlic oven recipe salt simmer knife",
    "chess": "pawn knight opening endgame rook bishop gambit board",
    "sleep": "dream night pillow rest melatonin nap insomnia bedtime",
    "coffee": "espresso beans roast grinder brew crema barista mug",
    "rivers": "delta flood current bank estuary basin tributary silt",
    "volcano": "lava magma eruption crater ash vent caldera basalt",
    "gardens": "soil compost seedling prune mulch bloom trellis weed",
}


def make_words(topics, *, start_ms=0, speaker="S1", pause_every=None, pause_ms=2_500):
    """[(topic, minutes)] -> transcript words. Optional `pause_every` adds long pauses."""
    words = []
    t = start_ms
    count = 0
    for topic, minutes in topics:
        vocab = TOPIC_VOCAB[topic].split()
        end = t + int(minutes * 60_000)
        k = 0
        while t < end:
            per_word = SENTENCE_MS // WORDS_PER_SENTENCE
            for j in range(WORDS_PER_SENTENCE):
                w = vocab[(k + j) % len(vocab)]
                if j == 0:
                    w = w.capitalize()
                if j == WORDS_PER_SENTENCE - 1:
                    w += "."
                words.append(
                    {"word": w, "start_ms": t, "end_ms": t + per_word - 20, "speaker": speaker}
                )
                t += per_word
            k += 1
            count += 1
            gap = GAP_MS
            if pause_every and count % pause_every == 0:
                gap = pause_ms
            t += gap
    return words


class TopicEmbedder:
    name = "topic-fake"

    def __init__(self):
        self.calls = 0
        self.topics = list(TOPIC_VOCAB)
        self.vocab = {w: i for i, t in enumerate(self.topics) for w in TOPIC_VOCAB[t].split()}

    def embed(self, texts):
        self.calls += 1
        # 384 wide like the real model (segments.embedding is vector(384)); the rest stays 0.
        out = np.zeros((len(texts), 384), dtype=np.float32)
        for row, text in enumerate(texts):
            for w in text.lower().replace(".", "").split():
                if w in self.vocab:
                    out[row, self.vocab[w]] += 1.0
            rng = np.random.default_rng(zlib.crc32(text.encode()))
            out[row, len(self.topics) : len(self.topics) + 8] = rng.normal(0, 0.3, 8)
        return normalize_rows(out)


@pytest.fixture
def topic_embedder():
    return TopicEmbedder()


@pytest.fixture(name="make_words")
def make_words_fixture():
    return make_words


def write_wav(path, seconds, *, amplitude=0.1, noise=0.0, burst_s=None, rate=16_000, seed=0):
    """Mono 16-bit WAV of a 440 Hz tone. `burst_s` alternates tone and silence (like speech
    with pauses); `noise` adds white noise at that amplitude throughout."""
    import wave

    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * rate)) / rate
    x = amplitude * np.sin(2 * np.pi * 440 * t)
    if burst_s:
        x *= (np.floor(t / burst_s) % 2 == 0).astype(float)
    if noise:
        x += noise * rng.standard_normal(len(t))
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(pcm.tobytes())
    return path


@pytest.fixture(name="write_wav")
def write_wav_fixture():
    return write_wav
