import time
import uuid
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
import redis
from sqlalchemy import insert, select, update

from podtok_api.feed_cache import RedisFeedCache
from podtok_api.routers.feed import get_feed_ranker
from podtok_core import get_settings
from podtok_core.db import (
    EMBEDDING_DIM,
    Episode,
    FeedRequest,
    ReviewStatus,
    Segment,
    SegmentPool,
    Show,
    Topic,
)

TOPICS = ["science", "history", "comedy", "sports", "business", "arts"]
FIELDS = {
    "id",
    "episode_id",
    "show_id",
    "show_name",
    "artwork_url",
    "title",
    "topics",
    "start_ms",
    "end_ms",
    "duration_ms",
    "audio_url",
    "intro_audio_url",
    "embedding",
    "slot",
}


@pytest.fixture
def catalog(db):
    """6 topics x 4 shows x 3 servable segments, an embedding direction per topic."""
    rng = np.random.default_rng(3)
    ids = {}
    for t, topic in enumerate(TOPICS):
        for n in range(4):
            show = Show(rss_url=f"https://example.com/{topic}-{n}.xml", title=f"{topic}-{n}")
            db.add(show)
            db.flush()
            ep = Episode(
                show_id=show.id,
                guid="g",
                title="E",
                audio_url="https://x/e.mp3",
                published_at=datetime.now(UTC) - timedelta(days=n),
            )
            db.add(ep)
            db.flush()
            rows = []
            for k in range(3):
                v = np.zeros(EMBEDDING_DIM)
                v[t] = 1.0
                v[len(TOPICS) :] = rng.normal(0, 0.02, EMBEDDING_DIM - len(TOPICS))
                v /= np.linalg.norm(v)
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
                        "embedding": v.tolist(),
                        "review_status": ReviewStatus.APPROVED,
                        "audio_url": f"https://s3/segments/{sid}.opus",
                        "intro_audio_url": f"https://s3/intros/{sid}.opus",
                        "pool": SegmentPool.TEST,
                        "listen_count": int(rng.integers(0, 500)),
                    }
                )
                ids[f"{show.title}/{k}"] = sid
            db.execute(insert(Segment), rows)
    return ids


@pytest.fixture
def session_id(client, auth_headers):
    resp = client.post("/sessions", headers=auth_headers, json={})
    assert resp.status_code == 201
    return resp.json()["id"]


def get_feed(client, headers, session_id, **params):
    return client.get("/feed", headers=headers, params={"session_id": session_id, **params})


def onboard(client, db, headers, *slugs, family_mode=False):
    topic_ids = dict(db.execute(select(Topic.slug, Topic.id)).all())
    resp = client.post(
        "/onboarding",
        headers=headers,
        data={
            "topic_ids": [topic_ids[s] for s in slugs],
            "family_mode": "true" if family_mode else "false",
        },
    )
    assert resp.status_code == 200, resp.text


def test_feed_returns_ten_segments_with_every_field(client, db, catalog, auth_headers, session_id):
    resp = get_feed(client, auth_headers, session_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["session_id"] == session_id
    segments = body["segments"]
    assert len(segments) == 10
    for s in segments:
        assert set(s) == FIELDS
        assert s["audio_url"].startswith("https://s3/segments/")
        assert s["intro_audio_url"].startswith("https://s3/intros/")
        assert len(s["embedding"]) == EMBEDDING_DIM
        assert s["slot"] in ("ranked", "exploration")
    assert len({s["id"] for s in segments}) == 10
    shows = [s["show_id"] for s in segments]
    assert all(a != b for a, b in zip(shows, shows[1:], strict=False))

    [logged] = db.scalars(select(FeedRequest)).all()
    assert [str(i) for i in logged.segment_ids] == [s["id"] for s in segments]
    assert logged.cache_hit is False
    assert logged.listener == "none"  # cold start: popular and exploration
    assert logged.candidates > 10
    assert logged.latency_ms > 0


def test_feed_follows_onboarding_interests(client, db, catalog, auth_headers, session_id):
    onboard(client, db, auth_headers, "history", "arts")
    segments = get_feed(client, auth_headers, session_id).json()["segments"]
    ranked = [s for s in segments if s["slot"] == "ranked"]
    assert {s["topics"][0] for s in ranked[:2]} <= {"history", "arts"}
    # Two each in the top 10 (the diversity cap), exploration picks included.
    topics = [s["topics"][0] for s in segments]
    assert (topics.count("history"), topics.count("arts")) == (2, 2)
    assert db.scalar(select(FeedRequest.listener)) == "interests"


def test_exclude_keeps_segments_out_of_the_next_feed(client, db, catalog, auth_headers, session_id):
    first = get_feed(client, auth_headers, session_id).json()["segments"]
    held = [s["id"] for s in first[:5]]
    resp = get_feed(client, auth_headers, session_id, exclude=",".join(held))
    assert resp.status_code == 200
    again = {s["id"] for s in resp.json()["segments"]}
    assert len(again) == 10
    assert not again & set(held)


@pytest.mark.parametrize(("limit", "expected"), [(3, 3), (20, 20)])
def test_limit(client, catalog, auth_headers, session_id, limit, expected):
    resp = get_feed(client, auth_headers, session_id, limit=limit)
    assert len(resp.json()["segments"]) == expected


@pytest.mark.parametrize("limit", [0, 21, "ten"])
def test_limit_out_of_range(client, auth_headers, session_id, limit):
    assert get_feed(client, auth_headers, session_id, limit=limit).status_code == 422


def test_session_id_is_required_and_checked(client, auth_headers, other_auth_headers, session_id):
    resp = client.get("/feed", headers=auth_headers)
    assert resp.status_code == 400
    assert resp.json()["detail"] == "session_id is required"
    assert get_feed(client, auth_headers, "not-a-uuid").status_code == 400
    assert get_feed(client, auth_headers, str(uuid.uuid4())).status_code == 404
    assert get_feed(client, other_auth_headers, session_id).status_code == 403
    assert client.get("/feed", params={"session_id": session_id}).status_code == 401


def test_bad_exclude_lists(client, auth_headers, session_id):
    resp = get_feed(client, auth_headers, session_id, exclude="nope")
    assert resp.status_code == 400
    too_many = ",".join(str(uuid.uuid4()) for _ in range(201))
    assert get_feed(client, auth_headers, session_id, exclude=too_many).status_code == 400
    # Empty items and spaces are tolerated.
    ok = f" {uuid.uuid4()} ,,"
    assert get_feed(client, auth_headers, session_id, exclude=ok).status_code == 200


def test_ended_session_still_gets_a_feed(client, catalog, auth_headers, session_id):
    ended = datetime.now(UTC).isoformat()
    resp = client.patch(f"/sessions/{session_id}", headers=auth_headers, json={"ended_at": ended})
    assert resp.status_code == 200
    assert len(get_feed(client, auth_headers, session_id).json()["segments"]) == 10


def test_empty_catalog_gives_an_empty_feed(client, auth_headers, session_id):
    resp = get_feed(client, auth_headers, session_id)
    assert resp.status_code == 200
    assert resp.json()["segments"] == []


def test_family_mode_feed_has_no_explicit_segments(client, db, catalog, auth_headers, session_id):
    explicit = list(catalog.values())[::2]
    db.execute(update(Segment).where(Segment.id.in_(explicit)).values(explicit=True))
    onboard(client, db, auth_headers, "science", family_mode=True)
    segments = get_feed(client, auth_headers, session_id, limit=20).json()["segments"]
    assert len(segments) == 20
    assert not {s["id"] for s in segments} & {str(e) for e in explicit}


class CountingRanker:
    def __init__(self, inner):
        self.inner = inner
        self.calls = 0

    def generate(self, *args, **kwargs):
        self.calls += 1
        return self.inner.generate(*args, **kwargs)


@pytest.fixture
def counting_ranker(client):
    from podtok_api.main import app

    ranker = CountingRanker(app.dependency_overrides[get_feed_ranker]())
    app.dependency_overrides[get_feed_ranker] = lambda: ranker
    return ranker


def test_retries_are_served_from_the_cache(
    client, db, catalog, auth_headers, session_id, counting_ranker
):
    first = get_feed(client, auth_headers, session_id)
    retry = get_feed(client, auth_headers, session_id)
    assert retry.content == first.content
    assert counting_ranker.calls == 1
    hits = db.scalars(select(FeedRequest.cache_hit).order_by(FeedRequest.id)).all()
    assert hits == [False, True]

    # A different request (exclude, limit) is ranked afresh.
    held = first.json()["segments"][0]["id"]
    get_feed(client, auth_headers, session_id, exclude=held)
    get_feed(client, auth_headers, session_id, limit=5)
    assert counting_ranker.calls == 3


def test_new_events_drop_the_sessions_cached_feeds(
    client, catalog, auth_headers, session_id, counting_ranker
):
    first = get_feed(client, auth_headers, session_id).json()["segments"]
    skipped = first[0]["id"]
    resp = client.post(
        "/events",
        headers=auth_headers,
        json={
            "events": [
                {
                    "id": str(uuid.uuid4()),
                    "session_id": session_id,
                    "segment_id": skipped,
                    "type": "skip",
                    "position_ms": 5000,
                    "seconds_played": 5,
                    "ts": datetime.now(UTC).isoformat(),
                }
            ]
        },
    )
    assert resp.status_code == 200
    again = get_feed(client, auth_headers, session_id).json()["segments"]
    assert counting_ranker.calls == 2
    assert skipped not in {s["id"] for s in again}


def test_cache_entries_expire(feed_cache):
    now = [0.0]
    feed_cache.clock = lambda: now[0]
    user, session = uuid.uuid4(), uuid.uuid4()
    feed_cache.put(user, session, "k", "body")
    assert feed_cache.get(user, session, "k") == "body"
    now[0] = 61
    assert feed_cache.get(user, session, "k") is None


def test_feed_rate_limit(client, catalog, auth_headers, session_id, rate_limiter):
    for _ in range(60):
        rate_limiter.hit(f"feed:{_user_id(client, auth_headers)}", 60, 60)
    resp = get_feed(client, auth_headers, session_id)
    assert resp.status_code == 429
    assert resp.headers["Retry-After"] == "60"


def _user_id(client, headers):
    return client.get("/me", headers=headers).json()["id"]


def test_feed_latency(client, db, catalog, auth_headers, session_id):
    """Target p95 < 300 ms (uncached; distinct exclude lists defeat the cache)."""
    onboard(client, db, auth_headers, "science", "history", "comedy")
    durations = []
    for _ in range(20):
        started = time.perf_counter()
        resp = get_feed(client, auth_headers, session_id, exclude=str(uuid.uuid4()))
        durations.append(time.perf_counter() - started)
        assert resp.status_code == 200
    assert sorted(durations)[18] < 0.3


def test_redis_feed_cache_round_trip():
    client = redis.Redis.from_url(get_settings().redis_url)
    try:
        client.ping()
    except redis.RedisError:
        pytest.skip("Redis not reachable; run `make up`")
    cache = RedisFeedCache(client, ttl_s=5)
    user, a, b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cache.put(user, a, "k1", '{"x": 1}')
    cache.put(user, b, "k1", '{"x": 2}')
    assert cache.get(user, a, "k1") == '{"x": 1}'
    assert cache.get(user, a, "k2") is None
    assert 0 < client.ttl(f"feed:{user}:{a}") <= 5
    cache.invalidate(user, {a})
    assert cache.get(user, a, "k1") is None
    assert cache.get(user, b, "k1") == '{"x": 2}'
    cache.invalidate(user, {b})


def test_redis_feed_cache_fails_open():
    cache = RedisFeedCache(redis.Redis(port=1, socket_connect_timeout=0.1))
    user, session = uuid.uuid4(), uuid.uuid4()
    assert cache.get(user, session, "k") is None
    cache.put(user, session, "k", "{}")
    cache.invalidate(user, {session})


def test_switching_family_mode_drops_cached_feeds(
    client, db, catalog, auth_headers, session_id, counting_ranker
):
    explicit = list(catalog.values())[::2]
    db.execute(update(Segment).where(Segment.id.in_(explicit)).values(explicit=True))
    before = get_feed(client, auth_headers, session_id, limit=20).json()["segments"]
    assert {s["id"] for s in before} & {str(e) for e in explicit}

    assert client.patch("/me", headers=auth_headers, json={"family_mode": True}).status_code == 200
    after = get_feed(client, auth_headers, session_id, limit=20).json()["segments"]
    assert counting_ranker.calls == 2  # not the cached pre-switch feed
    assert not {s["id"] for s in after} & {str(e) for e in explicit}

    # Sending the same value again changes nothing and keeps the cache.
    client.patch("/me", headers=auth_headers, json={"family_mode": True})
    get_feed(client, auth_headers, session_id, limit=20)
    assert counting_ranker.calls == 2


def test_changing_interests_drops_cached_feeds(
    client, db, catalog, auth_headers, session_id, counting_ranker
):
    get_feed(client, auth_headers, session_id)
    onboard(client, db, auth_headers, "history")
    get_feed(client, auth_headers, session_id)
    assert counting_ranker.calls == 2
