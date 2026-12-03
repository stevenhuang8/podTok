import uuid
from datetime import UTC, datetime, timedelta

import pytest

from podtok_core.db import Episode, LibraryItem, Show


@pytest.fixture
def show(db) -> Show:
    show = Show(
        rss_url=f"https://example.com/{uuid.uuid4()}.xml",
        title="How Things Work",
        artwork_url="https://example.com/art.jpg",
    )
    db.add(show)
    db.flush()
    return show


def _episode(db, show, title="Episode", duration_ms=3_600_000) -> Episode:
    episode = Episode(
        show_id=show.id,
        guid=str(uuid.uuid4()),
        title=title,
        audio_url=f"https://cdn.example.com/{uuid.uuid4()}.mp3",
        duration_ms=duration_ms,
    )
    db.add(episode)
    db.flush()
    return episode


# --- keep going ----------------------------------------------------------------------


def test_continue_returns_episode_and_start(client, db, auth_headers, show):
    episode = _episode(db, show, "Bridges")
    resp = client.get(
        f"/episodes/{episode.id}/continue", params={"from_ms": 754_000}, headers=auth_headers
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "episode_id": str(episode.id),
        "title": "Bridges",
        "show_id": str(show.id),
        "show_title": "How Things Work",
        "artwork_url": "https://example.com/art.jpg",
        "audio_url": episode.audio_url,
        "duration_ms": 3_600_000,
        "start_ms": 754_000,
    }


def test_continue_clamps_and_defaults(client, db, auth_headers, show):
    episode = _episode(db, show, duration_ms=60_000)
    url = f"/episodes/{episode.id}/continue"
    assert client.get(url, headers=auth_headers).json()["start_ms"] == 0
    resp = client.get(url, params={"from_ms": 90_000}, headers=auth_headers)
    assert resp.json()["start_ms"] == 60_000
    assert client.get(url, params={"from_ms": -1}, headers=auth_headers).status_code == 422


def test_continue_unknown_episode_404(client, auth_headers):
    resp = client.get(f"/episodes/{uuid.uuid4()}/continue", headers=auth_headers)
    assert resp.status_code == 404


def test_continue_requires_auth(client, db, show):
    assert client.get(f"/episodes/{_episode(db, show).id}/continue").status_code == 401


# --- library -------------------------------------------------------------------------


def test_library_lifecycle(client, db, auth_headers, show):
    episode = _episode(db, show, "Tunnels")
    assert client.get("/library", headers=auth_headers).json() == []

    resp = client.post(
        "/library", headers=auth_headers, json={"episode_id": str(episode.id), "position_ms": 5000}
    )
    assert resp.status_code == 201
    saved = resp.json()
    assert saved["title"] == "Tunnels" and saved["show_title"] == "How Things Work"
    assert saved["position_ms"] == 5000
    datetime.fromisoformat(saved["saved_at"])

    listed = client.get("/library", headers=auth_headers).json()
    assert [i["episode_id"] for i in listed] == [str(episode.id)]

    resp = client.patch(
        f"/library/{episode.id}", headers=auth_headers, json={"position_ms": 120_000}
    )
    assert resp.status_code == 200
    assert resp.json()["position_ms"] == 120_000

    assert client.delete(f"/library/{episode.id}", headers=auth_headers).status_code == 204
    assert client.get("/library", headers=auth_headers).json() == []
    # Deleting again is fine.
    assert client.delete(f"/library/{episode.id}", headers=auth_headers).status_code == 204


def test_resaving_keeps_position_unless_given(client, db, auth_headers, show):
    episode = _episode(db, show)
    body = {"episode_id": str(episode.id)}
    client.post("/library", headers=auth_headers, json={**body, "position_ms": 42_000})
    assert client.post("/library", headers=auth_headers, json=body).json()["position_ms"] == 42_000
    resp = client.post("/library", headers=auth_headers, json={**body, "position_ms": 7_000})
    assert resp.json()["position_ms"] == 7_000
    assert len(client.get("/library", headers=auth_headers).json()) == 1


def test_library_newest_first(client, db, auth_headers, show):
    episodes = [_episode(db, show, f"E{i}") for i in range(3)]
    user_id = uuid.UUID(client.get("/me", headers=auth_headers).json()["id"])
    base = datetime(2026, 11, 1, tzinfo=UTC)
    for i, e in enumerate(episodes):
        db.add(LibraryItem(user_id=user_id, episode_id=e.id, saved_at=base + timedelta(days=i)))
    db.flush()
    titles = [i["title"] for i in client.get("/library", headers=auth_headers).json()]
    assert titles == ["E2", "E1", "E0"]


def test_library_is_per_user(client, db, auth_headers, other_auth_headers, show):
    episode = _episode(db, show)
    client.post("/library", headers=auth_headers, json={"episode_id": str(episode.id)})
    assert client.get("/library", headers=other_auth_headers).json() == []
    resp = client.patch(
        f"/library/{episode.id}", headers=other_auth_headers, json={"position_ms": 1}
    )
    assert resp.status_code == 404
    client.delete(f"/library/{episode.id}", headers=other_auth_headers)
    assert len(client.get("/library", headers=auth_headers).json()) == 1


def test_library_unknown_episode_404(client, auth_headers):
    resp = client.post("/library", headers=auth_headers, json={"episode_id": str(uuid.uuid4())})
    assert resp.status_code == 404
    resp = client.patch(f"/library/{uuid.uuid4()}", headers=auth_headers, json={"position_ms": 1})
    assert resp.status_code == 404


def test_library_position_clamped_to_duration(client, db, auth_headers, show):
    episode = _episode(db, show, duration_ms=10_000)
    resp = client.post(
        "/library",
        headers=auth_headers,
        json={"episode_id": str(episode.id), "position_ms": 99_999},
    )
    assert resp.json()["position_ms"] == 10_000


def test_library_requires_auth(client):
    assert client.get("/library").status_code == 401
