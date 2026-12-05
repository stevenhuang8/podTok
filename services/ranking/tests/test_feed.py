import time
import uuid
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from sqlalchemy import insert, select, update

from podtok_core.db import (
    EMBEDDING_DIM,
    DriveSession,
    Episode,
    EventType,
    ListenerEmbedding,
    PlaybackEvent,
    ReviewStatus,
    Segment,
    SegmentPool,
    Show,
    Topic,
    User,
    UserInterest,
    UserSubscription,
)
from podtok_core.db.models import InterestSource
from podtok_ranking.feed import (
    NOT_FOR_ME_PENALTY,
    Candidate,
    FeedRanker,
    ScoreContext,
    Source,
    TopicEmbeddings,
    rerank,
    retrieve,
    score,
)

TOPICS = ["science", "history", "comedy", "sports", "business", "arts"]
AXIS = {t: i for i, t in enumerate(TOPICS)}
NOW = datetime.now(UTC)


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def topic_vector(topic, rng, noise=0.3):
    v = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    v[AXIS[topic]] = 1.0
    v[len(TOPICS) :] = rng.normal(0, noise / np.sqrt(EMBEDDING_DIM), EMBEDDING_DIM - len(TOPICS))
    return unit(v)


# --- pure unit tests: score and rerank ------------------------------------------------------


def cand(show="a", topics=("science",), score_=0.0, sources=("ann",), **kw):
    c = Candidate(
        id=kw.pop("id", uuid.uuid4()),
        episode_id=uuid.uuid4(),
        show_id=uuid.uuid5(uuid.NAMESPACE_DNS, show),
        show_title=show,
        artwork_url=None,
        title="t",
        topics=list(topics),
        start_ms=0,
        end_ms=300_000,
        duration_ms=300_000,
        audio_url="a",
        intro_audio_url="i",
        listen_count=kw.pop("listen_count", 0),
        pool=SegmentPool.TEST,
        published_at=kw.pop("published_at", None),
        embedding=kw.pop("embedding", unit(np.ones(EMBEDDING_DIM))),
        sources=set(sources),
    )
    c.score = score_
    return c


def context(**kw):
    base = dict(
        interests=[],
        listener=None,
        skipped_topics=set(),
        not_for_me_shows=set(),
        not_for_me_vectors=None,
        now=NOW,
    )
    return ScoreContext(**{**base, **kw})


def test_score_parts():
    rng = np.random.default_rng(0)
    sci = topic_vector("science", rng)
    c = cand(
        topics=["science"],
        embedding=sci,
        listen_count=400,
        published_at=NOW - timedelta(days=2),
    )
    ctx = context(interests=[(1.0, unit(np.eye(EMBEDDING_DIM)[0])), (0.5, sci)])
    total = score(c, ctx)
    assert c.parts["topic_match"] == pytest.approx(max(float(sci[0]), 0.5))
    assert c.parts["fresh"] == 0.1
    assert c.parts["popularity"] == pytest.approx(0.2)
    assert total == pytest.approx(sum(c.parts.values()))


def test_score_caps_popularity_and_ignores_old_episodes():
    c = cand(listen_count=1_000_000, published_at=NOW - timedelta(days=8))
    score(c, context())
    assert c.parts["popularity"] == 0.5  # uncapped it would outweigh a not-for-me penalty
    assert c.parts["fresh"] == 0.0
    assert c.parts["topic_match"] == 0.0


def test_score_falls_back_to_the_listener_without_interests():
    rng = np.random.default_rng(1)
    v = topic_vector("history", rng)
    c = cand(embedding=v)
    score(c, context(listener=v))
    assert c.parts["topic_match"] == pytest.approx(1.0)


def test_score_penalties():
    rng = np.random.default_rng(2)
    marked = topic_vector("comedy", rng, noise=0.05)
    similar = cand(show="x", topics=["comedy"], embedding=topic_vector("comedy", rng, 0.05))
    same_show = cand(show="bad", topics=["sports"], embedding=topic_vector("sports", rng))
    unrelated = cand(show="y", topics=["history"], embedding=topic_vector("history", rng))
    ctx = context(
        skipped_topics={"history"},
        not_for_me_shows={uuid.uuid5(uuid.NAMESPACE_DNS, "bad")},
        not_for_me_vectors=marked[None, :],
    )
    for c in (similar, same_show, unrelated):
        score(c, ctx)
    assert similar.parts["not_for_me"] == NOT_FOR_ME_PENALTY
    assert same_show.parts["not_for_me"] == NOT_FOR_ME_PENALTY
    assert unrelated.parts["not_for_me"] == 0.0
    assert unrelated.parts["skip"] == -1.0
    assert similar.parts["skip"] == 0.0


def shows_of(picked):
    return [c.show_title for c, _ in picked]


def test_rerank_never_repeats_a_show_back_to_back():
    cands = [cand("a", score_=9 - i, topics=[TOPICS[i % 6]]) for i in range(5)] + [
        cand("b", score_=1, topics=["arts"]),
        cand("c", score_=0.5, topics=["arts"]),
    ]
    picked = rerank(cands, 7)
    names = shows_of(picked)
    assert names[:5] == ["a", "b", "a", "c", "a"]
    # Only show "a" is left: the rule gives way rather than end the feed early.
    assert names[5:] == ["a", "a"]


def test_rerank_limits_a_primary_topic_to_two_in_the_top_ten():
    cands = [cand(f"s{i}", topics=["science"], score_=10 - i * 0.1) for i in range(5)]
    cands += [cand(f"h{i}", topics=["history", "science"], score_=1 - i * 0.1) for i in range(3)]
    picked = rerank(cands, 6)
    primaries = [c.primary_topic for c, _ in picked]
    assert primaries[:4] == ["science", "science", "history", "history"]
    # Then topics run out: the rule gives way.
    assert primaries.count("science") == 4 - 1 + 1


def test_rerank_puts_explorers_in_slots_3_and_9():
    cands = [cand(f"s{i}", topics=[TOPICS[i % 6]], score_=20 - i) for i in range(12)]
    explorers = [
        cand(f"e{i}", topics=[TOPICS[(i + 3) % 6]], score_=-5 - i, sources=["exploration"])
        for i in range(3)
    ]
    picked = rerank(cands + explorers, 10)
    slots = [slot for _, slot in picked]
    assert [i for i, s in enumerate(slots) if s == "exploration"] == [2, 8]
    assert picked[2][0].show_title == "e0" and picked[8][0].show_title == "e1"


def test_rerank_skips_an_explorer_that_would_repeat_the_show():
    cands = [cand("a", score_=3), cand("b", score_=2, topics=["arts"])]
    explorer = cand("b", score_=1, topics=["comedy"], sources=["exploration"])
    picked = rerank([*cands, explorer], 3)
    assert [slot for _, slot in picked] == ["ranked", "ranked", "ranked"]
    assert shows_of(picked) == ["a", "b", "b"]  # only b is left at the end


# --- database tests ----------------------------------------------------------------------


@pytest.fixture
def world(db):
    """A catalog: 6 topics x 5 shows x 4 segments each, all servable, plus odd cases."""
    rng = np.random.default_rng(7)
    topic_ids = dict(db.execute(select(Topic.slug, Topic.id)).all())
    shows, segments = {}, {}
    for topic in TOPICS:
        for n in range(5):
            show = Show(rss_url=f"https://example.com/{topic}-{n}.xml", title=f"{topic}-{n}")
            db.add(show)
            db.flush()
            shows[show.title] = show
            ep = Episode(
                show_id=show.id,
                guid="g",
                title="E",
                audio_url="https://x/e.mp3",
                published_at=NOW - timedelta(days=1 + n * 5),
            )
            db.add(ep)
            db.flush()
            rows = []
            for k in range(4):
                sid = uuid.uuid4()
                rows.append(
                    {
                        "id": sid,
                        "episode_id": ep.id,
                        "start_ms": k * 300_000,
                        "end_ms": (k + 1) * 300_000,
                        "duration_ms": 300_000,
                        "title": f"{show.title}/{k}",
                        "topics": [topic],
                        "embedding": topic_vector(topic, rng).tolist(),
                        "review_status": ReviewStatus.APPROVED,
                        "audio_url": f"https://s3/{sid}.opus",
                        "intro_audio_url": f"https://s3/i/{sid}.opus",
                        "pool": SegmentPool.TEST,
                        "listen_count": int(rng.integers(0, 2000)),
                    }
                )
                segments[f"{show.title}/{k}"] = sid
            db.execute(insert(Segment), rows)
    user = User(auth_provider="email", auth_id=f"{uuid.uuid4()}@x")
    db.add(user)
    db.flush()
    drive = DriveSession(user_id=user.id)
    db.add(drive)
    db.flush()
    return type(
        "World",
        (),
        {
            "db": db,
            "user": user,
            "session": drive,
            "shows": shows,
            "segments": segments,
            "topic_ids": topic_ids,
            "rng": rng,
        },
    )


def add_interests(w, *slugs, weight=1.0):
    for slug in slugs:
        w.db.add(
            UserInterest(
                user_id=w.user.id,
                topic_id=w.topic_ids[slug],
                weight=weight,
                source=InterestSource.ONBOARDING,
            )
        )
    w.db.flush()


def event(w, kind, segment_id, *, session=True, seconds=None, ago_s=0):
    w.db.add(
        PlaybackEvent(
            id=uuid.uuid4(),
            user_id=w.user.id,
            session_id=w.session.id if session else None,
            segment_id=segment_id,
            type=kind,
            seconds_played=seconds,
            ts=NOW - timedelta(seconds=ago_s),
        )
    )
    w.db.flush()


def expire_listener(w):
    w.db.execute(
        update(ListenerEmbedding)
        .where(ListenerEmbedding.user_id == w.user.id)
        .values(updated_at=NOW - timedelta(hours=1))
    )


def feed(w, **kw):
    kw.setdefault("session_id", w.session.id)
    return FeedRanker().generate(w.db, w.user.id, **kw)


def topic_of(item):
    return item.topics[0]


def test_cold_start_serves_popular_and_exploration(world):
    result = feed(world)
    assert result.listener == "none"
    assert len(result.items) == 10
    sources = {s for i in result.items for s in i.sources}
    assert Source.ANN not in sources
    assert sources <= {Source.POPULAR, Source.EXPLORATION}
    item = result.items[0]
    assert item.audio_url and item.intro_audio_url
    assert len(item.embedding) == EMBEDDING_DIM
    assert item.show_title in world.shows


def test_interests_steer_the_feed_and_sources_are_mixed(world):
    add_interests(world, "science", "history", "comedy")
    result = feed(world)
    assert result.listener == "interests"
    assert len(result.items) == 10
    # Each interest gets exactly two of the top 10 (exploration picks count too); the
    # diversity rule then lets other topics in.
    topics = [topic_of(i) for i in result.items]
    assert [topics.count(t) for t in ("science", "history", "comedy")] == [2, 2, 2]
    ranked = [i for i in result.items if i.slot == "ranked"]
    assert topic_of(ranked[0]) in {"science", "history", "comedy"}
    sources = {s for i in result.items for s in i.sources}
    assert {Source.ANN, Source.POPULAR, Source.EXPLORATION} <= sources
    assert [i.slot for i in result.items].count("exploration") == 2  # slots 3 and 9
    stored = world.db.get(ListenerEmbedding, world.user.id)
    assert stored is not None


def test_no_two_consecutive_segments_from_one_show(world):
    add_interests(world, "science")
    for _ in range(3):
        items = feed(world, limit=20).items
        assert all(a.show_id != b.show_id for a, b in zip(items, items[1:], strict=False))


def test_topic_diversity_in_the_top_ten(world):
    add_interests(world, "science")
    items = feed(world).items
    ranked_topics = [topic_of(i) for i in items if i.slot == "ranked"]
    assert ranked_topics.count("science") == 2


def test_session_skip_down_ranks_the_topic(world):
    add_interests(world, "science", "history", weight=1.0)
    before = feed(world).items
    first_science = next(i for i in before if topic_of(i) == "science")
    event(world, EventType.SKIP, first_science.id)
    after = feed(world).items
    assert first_science.id not in {i.id for i in after}  # met this session
    top_ranked = [i for i in after if i.slot == "ranked"][:2]
    assert all(topic_of(i) == "history" for i in top_ranked)
    # Another session: the skip no longer counts.
    other = DriveSession(user_id=world.user.id)
    world.db.add(other)
    world.db.flush()
    fresh = feed(world, session_id=other.id).items
    assert topic_of([i for i in fresh if i.slot == "ranked"][0]) in {"science", "history"}


def test_not_for_me_excludes_the_segment_its_show_and_similar_ones(world):
    add_interests(world, "comedy", "sports")
    target = world.segments["comedy-0/0"]
    event(world, EventType.NOT_FOR_ME, target, session=False)
    for _ in range(3):
        items = feed(world, limit=20).items
        assert target not in {i.id for i in items}
        assert "comedy-0" not in {i.show_title for i in items}
        assert all(topic_of(i) != "comedy" for i in items if i.slot == "ranked")


def test_family_mode_hides_explicit_segments(world):
    explicit_ids = list(world.segments.values())[::2]
    world.db.execute(update(Segment).where(Segment.id.in_(explicit_ids)).values(explicit=True))
    add_interests(world, "science", "arts")
    assert any(i.id in explicit_ids for i in feed(world, limit=20).items)
    world.user.family_mode = True
    world.db.flush()
    for _ in range(3):
        assert not any(i.id in explicit_ids for i in feed(world, limit=20).items)


def test_unservable_and_needs_visuals_are_never_served(world):
    add_interests(world, "science")
    science = [v for k, v in world.segments.items() if k.startswith("science")]
    blocked = {
        science[0]: {"needs_visuals": True},
        science[1]: {"intro_audio_url": None},
        science[2]: {"review_status": ReviewStatus.PENDING},
        science[3]: {"audio_url": None},
    }
    for sid, values in blocked.items():
        world.db.execute(update(Segment).where(Segment.id == sid).values(**values))
    for _ in range(3):
        ids = {i.id for i in feed(world, limit=20).items}
        assert not ids & set(blocked)


def test_excluded_and_finished_segments_are_not_offered_again(world):
    add_interests(world, "history")
    first = feed(world, session_id=None).items
    finished = first[0].id
    event(world, EventType.COMPLETE, finished, session=False, seconds=290)
    held = {i.id for i in first[1:4]}
    again = feed(world, session_id=None, exclude=held).items
    assert not ({finished} | held) & {i.id for i in again}


def test_listener_embedding_is_cached_then_blends_in_history(world):
    add_interests(world, "science")
    assert feed(world).listener == "interests"
    assert feed(world).listener == "cached"
    for k in range(3):
        event(world, EventType.COMPLETE, world.segments[f"arts-{k}/0"], seconds=280.0)
    expire_listener(world)
    assert feed(world).listener == "blend"
    vec = np.asarray(world.db.get(ListenerEmbedding, world.user.id).vector)
    # 3 completions: history weighs 3/8; the vector leans to science but has moved to arts.
    assert vec[AXIS["science"]] > vec[AXIS["arts"]] > 0.3


def test_history_alone_drives_ann(world):
    for k in range(4):
        event(world, EventType.COMPLETE, world.segments[f"sports-{k}/1"], seconds=200.0)
    result = feed(world)
    assert result.listener == "history"
    ranked = [i for i in result.items if i.slot == "ranked"]
    assert [topic_of(i) for i in ranked[:2]] == ["sports", "sports"]
    assert Source.ANN in ranked[0].sources


def test_subscriptions_source(world):
    show = world.shows["business-4"]
    world.db.add(UserSubscription(user_id=world.user.id, show_id=show.id))
    world.db.flush()
    found = retrieve(world.db, None, world.user.id, family_mode=False, exclude=())
    subscribed = {sid for sid, sources in found.items() if Source.SUBSCRIPTIONS in sources}
    assert subscribed == {world.segments[f"business-4/{k}"] for k in range(4)}


def test_popular_prefers_the_main_pool(world):
    main = [world.segments["arts-1/2"], world.segments["history-2/3"]]
    world.db.execute(update(Segment).where(Segment.id.in_(main)).values(pool=SegmentPool.MAIN))
    result = feed(world, limit=20)
    popular = {i.id for i in result.items if Source.POPULAR in i.sources}
    assert popular == set(main)


def test_topic_embeddings_cache_expires():
    calls = []

    class Counting(TopicEmbeddings):
        @staticmethod
        def compute(session):
            calls.append(1)
            return {}

    now = [0.0]
    cache = Counting(ttl_s=10, clock=lambda: now[0])
    cache.get(None)
    cache.get(None)
    now[0] = 11
    cache.get(None)
    assert len(calls) == 2


def test_feed_latency(world):
    """Target p95 < 300 ms. The test catalog is small (120 segments); NOTES has a larger run."""
    add_interests(world, "science", "history", "comedy")
    ranker = FeedRanker()
    durations = []
    for _ in range(20):
        expire_listener(world)
        started = time.perf_counter()
        ranker.generate(world.db, world.user.id, session_id=world.session.id)
        durations.append(time.perf_counter() - started)
    assert sorted(durations)[18] < 0.3
