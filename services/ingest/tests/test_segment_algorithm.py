import pytest

from podtok_ingest.segment.boundaries import (
    MAX_MS,
    MIN_MS,
    boundary_scores,
    choose_cuts,
    window_similarities,
)
from podtok_ingest.segment.sentences import build_sentences, ends_sentence


def w(word, start, end=None, speaker="S1"):
    return {"word": word, "start_ms": start, "end_ms": end or start + 200, "speaker": speaker}


# --- sentences -----------------------------------------------------------------------


def test_sentences_split_on_terminal_punctuation():
    words = [w("Hello", 0), w("there.", 300), w("How", 1000), w("are", 1300), w("you?", 1600)]
    s = build_sentences(words)
    assert [x.text for x in s] == ["Hello there.", "How are you?"]
    assert [x.start_ms for x in s] == [0, 1000]
    assert s[1].pause_before_ms == 500
    assert all(x.clean_start for x in s)


@pytest.mark.parametrize(
    ("word", "ends"),
    [("done.", True), ("why?", True), ('"stop!"', True), ("Dr.", False), ("e.g.", False),
     ("3.5", False), ("well,", False), ("(really.)", True)],
)  # fmt: skip
def test_ends_sentence(word, ends):
    assert ends_sentence(word) is ends


def test_speaker_change_starts_a_sentence():
    words = [w("So", 0), w("I", 300), w("Right.", 700, speaker="S2"), w("but", 1200, speaker="S2")]
    s = build_sentences(words)
    assert [x.text for x in s] == ["So I", "Right.", "but"]  # "but": after punctuation
    assert [x.speaker for x in s] == ["S1", "S2", "S2"]
    assert s[1].clean_start  # capitalised, new speaker


def test_unpunctuated_run_breaks_at_a_pause_but_not_cleanly():
    words = [w(f"w{i}", i * 300) for i in range(62)] + [w("then", 62 * 300 + 1000)]
    s = build_sentences(words, max_words=60)
    assert [x.word_count for x in s] == [62, 1]
    assert not s[1].clean_start


def test_blank_words_are_skipped():
    assert build_sentences([w(" ", 0), w("Hi.", 10)])[0].text == "Hi."


# --- boundaries & cuts ---------------------------------------------------------------


def plan(words, embedder):
    sentences = build_sentences(words)
    emb = embedder.embed([s.text for s in sentences])
    scores = boundary_scores(sentences, window_similarities(sentences, emb))
    return sentences, choose_cuts(sentences, scores)


def assert_valid(cuts, sentences):
    for c in cuts:
        assert MIN_MS <= c.duration_ms <= MAX_MS
        assert c.start == 0 or sentences[c.start].clean_start
    for a, b in zip(cuts, cuts[1:], strict=False):
        assert a.end <= b.start


def test_cuts_land_on_topic_shifts(make_words, topic_embedder):
    topics = [("bridges", 5), ("bees", 7), ("jazz", 8), ("taxes", 6), ("space", 4)]
    sentences, cuts = plan(make_words(topics), topic_embedder)
    assert_valid(cuts, sentences)
    shifts = [0, 5, 12, 20, 26]
    starts = [round(c.start_ms / 60_000, 1) for c in cuts]
    assert len(cuts) == 5
    for got, want in zip(starts, shifts, strict=True):
        assert abs(got - want) <= 0.15  # within about two sentences
    assert cuts[-1].end == len(sentences)  # nothing dropped


def test_hour_long_episode_gives_8_to_12_segments(make_words, topic_embedder):
    names = ["bridges", "bees", "jazz", "taxes", "space", "cooking", "chess", "sleep",
             "coffee", "rivers"]  # fmt: skip
    minutes = [6, 4, 7, 5, 8, 6, 5, 7, 6, 6]
    sentences, cuts = plan(make_words(list(zip(names, minutes, strict=True))), topic_embedder)
    assert_valid(cuts, sentences)
    assert 8 <= len(cuts) <= 12


def test_long_single_topic_is_split_into_valid_lengths(make_words, topic_embedder):
    sentences, cuts = plan(make_words([("bridges", 40)], pause_every=30), topic_embedder)
    assert_valid(cuts, sentences)
    # Cut at the weakest dips / longest pauses into feed-length pieces.
    assert 3 <= len(cuts) <= 8
    assert sum(c.duration_ms for c in cuts) > 38 * 60_000


def test_long_topic_too_long_for_one_segment(make_words, topic_embedder):
    sentences, cuts = plan(make_words([("bees", 4), ("jazz", 22), ("taxes", 5)]), topic_embedder)
    assert_valid(cuts, sentences)
    assert len(cuts) >= 4  # 22 min of jazz must be split


def test_short_episode_has_no_segments(make_words, topic_embedder):
    _, cuts = plan(make_words([("bridges", 2.5)]), topic_embedder)
    assert cuts == []


def test_short_tail_is_merged_or_dropped(make_words, topic_embedder):
    sentences, cuts = plan(make_words([("bees", 6), ("jazz", 6), ("taxes", 1)]), topic_embedder)
    assert_valid(cuts, sentences)
    assert len(cuts) == 2


def test_never_cuts_mid_sentence(make_words, topic_embedder):
    words = make_words([("bridges", 5), ("bees", 6)])
    # Strip punctuation around the topic shift so the shift has no clean sentence start.
    for x in words:
        if 4.5 * 60_000 <= x["start_ms"] <= 5.5 * 60_000:
            x["word"] = x["word"].rstrip(".").lower()
    sentences, cuts = plan(words, topic_embedder)
    assert_valid(cuts, sentences)
    for c in cuts:
        assert not (4.5 * 60_000 < c.start_ms < 5.5 * 60_000) or sentences[c.start].clean_start


def test_empty_transcript():
    assert choose_cuts([], []) == []
