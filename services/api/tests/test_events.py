import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import redis
from sqlalchemy import select

from podtok_api.event_stream import RedisEventPublisher
from podtok_core import get_settings
from podtok_core.db import Episode, PlaybackEvent, Segment, Show

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


@pytest.fixture
def session_id(client, auth_headers) -> str:
    return client.post("/sessions", headers=auth_headers, json={}).json()["id"]


@pytest.fixture
def segment(db) -> Segment:
    show = Show(rss_url=f"https://example.com/{uuid.uuid4()}.xml", title="Show")
    episode = Episode(show=show, guid="g", title="Ep", audio_url="https://example.com/a.mp3")
    segment = Segment(episode=episode, start_ms=0, end_ms=300_000, duration_ms=300_000)
    db.add_all([show, episode, segment])
    db.flush()
    return segment


def _event(session_id, segment_id=None, type="play", offset_s=0, **extra) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "session_id": session_id,
        "segment_id": str(segment_id) if segment_id else None,
        "type": type,
        "ts": (T0 + timedelta(seconds=offset_s)).isoformat(),
        **extra,
    }


def _post(client, headers, events):
    return client.post("/events", headers=headers, json={"events": events})


def _stored(db, ids) -> list[PlaybackEvent]:
    return list(db.scalars(select(PlaybackEvent).where(PlaybackEvent.id.in_(ids))))


def test_batch_is_stored_and_published(
    client, db, auth_headers, session_id, segment, event_publisher
):
    types = ["shown", "intro_heard", "play", "play", "skip", "more_like_this", "save", "rewind"]
    events = [
        _event(
            session_id,
            segment.id,
            t,
            offset_s=i,
            position_ms=i * 1000,
            seconds_played=float(i),
            vehicle_moving=True,
            metadata={"source": "test"},
        )
        for i, t in enumerate(types)
    ]
    events.append(_event(session_id, None, "drive_start", offset_s=-1))
    events.append(_event(session_id, None, "voice_command", 9, metadata={"success": True}))

    resp = _post(client, auth_headers, events)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"accepted": 10, "inserted": 10, "duplicates": 0}

    stored = {str(e.id): e for e in _stored(db, [e["id"] for e in events])}
    assert len(stored) == 10
    user_id = client.get("/me", headers=auth_headers).json()["id"]
    first = stored[events[2]["id"]]
    assert str(first.user_id) == user_id
    assert first.segment_id == segment.id
    assert first.position_ms == 2000 and first.seconds_played == 2.0
    assert first.vehicle_moving is True
    assert first.metadata_ == {"source": "test"}
    assert first.ts == T0 + timedelta(seconds=2)

    published = event_publisher.events
    assert len(published) == 10
    assert published[0]["type"] == "drive_start"  # ordered by device timestamp
    assert {p["id"] for p in published} == set(stored)


def test_resending_is_idempotent(client, db, auth_headers, session_id, segment, event_publisher):
    events = [_event(session_id, segment.id, offset_s=i) for i in range(5)]
    assert _post(client, auth_headers, events).json()["inserted"] == 5

    extra = _event(session_id, segment.id, offset_s=9)
    resp = _post(client, auth_headers, [*events, extra, extra])
    assert resp.json() == {"accepted": 6, "inserted": 1, "duplicates": 5}
    assert len(_stored(db, [e["id"] for e in events] + [extra["id"]])) == 6
    assert len(event_publisher.events) == 6  # duplicates are not re-published


def test_complete_increments_listen_count_once(client, db, auth_headers, session_id, segment):
    complete = _event(session_id, segment.id, "complete", seconds_played=290.0)
    _post(client, auth_headers, [complete, _event(session_id, segment.id, "play")])
    _post(client, auth_headers, [complete])  # re-sent
    db.expire_all()
    assert db.get(Segment, segment.id).listen_count == 1


def test_unknown_segment_is_kept_without_reference(client, db, auth_headers, session_id):
    missing = uuid.uuid4()
    event = _event(session_id, missing, "skip")
    resp = _post(client, auth_headers, [event])
    assert resp.status_code == 200
    (stored,) = _stored(db, [event["id"]])
    assert stored.segment_id is None
    assert stored.metadata_["unknown_segment_id"] == str(missing)


def test_unknown_session_rejects_batch(client, db, auth_headers, session_id):
    good = _event(session_id)
    bad = _event(str(uuid.uuid4()))
    resp = _post(client, auth_headers, [good, bad])
    assert resp.status_code == 400
    assert bad["session_id"] in resp.json()["detail"]
    assert _stored(db, [good["id"]]) == []


def test_other_users_session_rejected(client, auth_headers, other_auth_headers, session_id):
    resp = _post(client, other_auth_headers, [_event(session_id)])
    assert resp.status_code == 400


def test_event_without_session_is_allowed(client, db, auth_headers):
    event = _event(None, None, "survey_answer", metadata={"answer": "yes"})
    assert _post(client, auth_headers, [event]).status_code == 200
    assert len(_stored(db, [event["id"]])) == 1


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e.update(type="teleport"),
        lambda e: e.update(ts="2026-12-01T08:00:00"),  # no timezone
        lambda e: e.update(position_ms=-1),
        lambda e: e.update(id="not-a-uuid"),
        lambda e: e.update(metadata={"blob": "x" * 5000}),
    ],
    ids=["bad-type", "naive-ts", "negative-position", "bad-id", "huge-metadata"],
)
def test_invalid_event_422(client, auth_headers, session_id, mutate):
    event = _event(session_id)
    mutate(event)
    assert _post(client, auth_headers, [event]).status_code == 422


def test_batch_size_limits(client, auth_headers, session_id):
    assert _post(client, auth_headers, []).status_code == 422
    too_many = [_event(session_id, offset_s=i) for i in range(101)]
    assert _post(client, auth_headers, too_many).status_code == 422
    just_right = [_event(session_id, offset_s=i) for i in range(100)]
    assert _post(client, auth_headers, just_right).json()["inserted"] == 100


def test_hourly_event_rate_limit(client, db, auth_headers, session_id):
    for _ in range(10):
        batch = [_event(session_id, offset_s=i) for i in range(100)]
        assert _post(client, auth_headers, batch).status_code == 200
    over = _event(session_id)
    resp = _post(client, auth_headers, [over])
    assert resp.status_code == 429
    assert _stored(db, [over["id"]]) == []


def test_events_require_auth(client, session_id):
    assert client.post("/events", json={"events": [_event(session_id)]}).status_code == 401


def test_redis_publisher_writes_stream():
    client = redis.Redis.from_url(get_settings().redis_url)
    try:
        client.ping()
    except redis.RedisError:
        pytest.skip("Redis not reachable; run `make up`")
    stream = f"test:events:{uuid.uuid4()}"
    try:
        RedisEventPublisher(client, stream).publish([{"id": "a", "type": "play"}, {"id": "b"}])
        assert client.xlen(stream) == 2
        (_, fields), _ = client.xrange(stream)
        assert json.loads(fields[b"event"]) == {"id": "a", "type": "play"}
    finally:
        client.delete(stream)


def test_redis_publisher_swallows_outage():
    publisher = RedisEventPublisher(redis.Redis(port=1, socket_connect_timeout=0.1))
    publisher.publish([{"id": "a"}])  # does not raise
