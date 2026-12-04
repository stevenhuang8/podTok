import pytest

from podtok_ingest.enrich.audio import (
    AudioAnalysisError,
    analyze_segment_audio,
    quality_from,
)
from podtok_ingest.enrich.text import (
    excerpt,
    explicit_terms,
    join,
    pace_wpm,
    segment_embedding,
)


def w(word, start, end):
    return {"word": word, "start_ms": start, "end_ms": end, "speaker": "S1"}


WORDS = [
    w("Before.", 0, 400),
    w("Inside", 1000, 1400),
    w("here.", 1500, 1900),
    w("After", 3000, 3300),
]


def test_excerpt_uses_word_midpoints():
    assert join(excerpt(WORDS, 900, 2000)) == "Inside here."
    assert join(excerpt(WORDS, 1250, 3000)) == "here."  # "Inside" midpoint is 1200


def test_pace():
    words = [w("x", i * 400, i * 400 + 300) for i in range(150)]
    assert pace_wpm(words, 60_000) == 150
    assert pace_wpm(words, 0) is None


@pytest.mark.parametrize(
    ("text", "terms"),
    [
        ("What the fuck was that?", ["fuck"]),
        ("That's bullshit, and he's an asshole.", ["asshole", "bullshit"]),
        ("Damn, what the hell happened?", []),  # mild: not explicit
        ("Shitake mushrooms and a Scunthorpe cocktail with Dickens.", []),
        ("It was SHITTY weather.", ["shitty"]),
        ("flame retardant", []),
    ],
)
def test_explicit_terms(text, terms):
    assert explicit_terms(text) == terms


def test_segment_embedding_is_unit_mean(topic_embedder):
    words = [w("Steel", 0, 100), w("cable.", 100, 200), w("Honey", 300, 400), w("hive.", 400, 500)]
    vec = segment_embedding(words, topic_embedder)
    assert len(vec) == topic_embedder.embed(["x"]).shape[1]
    assert abs(sum(v * v for v in vec) - 1) < 1e-5
    assert segment_embedding([], topic_embedder) is None


# --- audio ---------------------------------------------------------------------------


def test_loudness_of_a_known_tone(tmp_path, write_wav):
    # A sine of amplitude 0.1: mean square 0.005 -> -0.691 + 10*log10(0.005) = -23.7 LUFS
    # (K-weighting is ~0 dB at 440 Hz).
    path = write_wav(tmp_path / "tone.wav", 20, amplitude=0.1)
    stats = analyze_segment_audio(path, 2_000, 18_000)
    assert stats.loudness_lufs == pytest.approx(-23.7, abs=0.6)
    louder = analyze_segment_audio(write_wav(tmp_path / "l.wav", 20, amplitude=0.2), 0, 20_000)
    assert louder.loudness_lufs - stats.loudness_lufs == pytest.approx(6.0, abs=0.3)


def test_clean_speechlike_audio_scores_higher_than_noisy(tmp_path, write_wav):
    clean = write_wav(tmp_path / "clean.wav", 30, amplitude=0.2, burst_s=0.7, noise=0.0005)
    noisy = write_wav(tmp_path / "noisy.wav", 30, amplitude=0.2, burst_s=0.7, noise=0.05)
    c = analyze_segment_audio(clean, 5_000, 25_000)
    n = analyze_segment_audio(noisy, 5_000, 25_000)
    assert c.snr_db > 40 and c.quality_score == 1.0
    assert n.snr_db < 15 and n.quality_score < 0.2


def test_clipping_is_penalised(tmp_path, write_wav):
    clipped = write_wav(tmp_path / "clip.wav", 10, amplitude=1.6, burst_s=0.5)
    stats = analyze_segment_audio(clipped, 0, 10_000)
    assert stats.clipped_fraction > 0.1 and stats.quality_score == 0.0


def test_time_range_is_respected(tmp_path, write_wav):
    import wave

    import numpy as np

    # 10 s quiet then 10 s loud: the second half alone must be ~12 dB louder.
    rate = 16_000
    t = np.arange(10 * rate) / rate
    x = np.concatenate([0.05 * np.sin(2 * np.pi * 440 * t), 0.2 * np.sin(2 * np.pi * 440 * t)])
    path = tmp_path / "two.wav"
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes((x * 32767).astype("<i2").tobytes())
    quiet = analyze_segment_audio(path, 1_000, 9_000)
    loud = analyze_segment_audio(path, 11_000, 19_000)
    assert loud.loudness_lufs - quiet.loudness_lufs == pytest.approx(12.0, abs=0.5)


def test_bad_audio(tmp_path, write_wav):
    junk = tmp_path / "junk.mp3"
    junk.write_bytes(b"this is not audio" * 100)
    with pytest.raises(AudioAnalysisError):
        analyze_segment_audio(junk, 0, 1000)
    path = write_wav(tmp_path / "short.wav", 5)
    with pytest.raises(AudioAnalysisError):
        analyze_segment_audio(path, 60_000, 90_000)  # past the end


def test_quality_mapping():
    assert quality_from(10, 0) == 0.0
    assert quality_from(25, 0) == 0.5
    assert quality_from(60, 0) == 1.0
    assert quality_from(60, 0.005) == 0.5
