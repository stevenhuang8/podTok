import uuid
from datetime import UTC, datetime, timedelta

from podtok_core.db import DriveSession


def _start(client, headers, **body) -> dict:
    resp = client.post("/sessions", headers=headers, json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_start_session(client, db, auth_headers):
    session = _start(client, auth_headers, expected_duration_ms=1_800_000, route_type="commute")
    assert session["ended_at"] is None
    assert session["route_type"] == "commute"
    assert session["expected_duration_ms"] == 1_800_000
    started = datetime.fromisoformat(session["started_at"])
    assert abs(datetime.now(UTC) - started) < timedelta(minutes=1)

    row = db.get(DriveSession, uuid.UUID(session["id"]))
    me = client.get("/me", headers=auth_headers).json()
    assert str(row.user_id) == me["id"]


def test_start_session_with_no_body_fields(client, auth_headers):
    session = _start(client, auth_headers)
    assert session["route_type"] is None and session["expected_duration_ms"] is None


def test_start_session_validates(client, auth_headers):
    resp = client.post("/sessions", headers=auth_headers, json={"expected_duration_ms": -5})
    assert resp.status_code == 422
    resp = client.post("/sessions", headers=auth_headers, json={"route_type": "x" * 33})
    assert resp.status_code == 422


def test_end_session(client, db, auth_headers):
    session = _start(client, auth_headers)
    ended = (datetime.now(UTC) + timedelta(minutes=20)).isoformat()
    resp = client.patch(
        f"/sessions/{session['id']}", headers=auth_headers, json={"ended_at": ended}
    )
    assert resp.status_code == 200
    assert datetime.fromisoformat(resp.json()["ended_at"]) == datetime.fromisoformat(ended)
    db.expire_all()
    assert db.get(DriveSession, uuid.UUID(session["id"])).ended_at is not None


def test_end_session_rejects_bad_times(client, auth_headers):
    session = _start(client, auth_headers)
    url = f"/sessions/{session['id']}"
    before = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    assert client.patch(url, headers=auth_headers, json={"ended_at": before}).status_code == 422
    assert client.patch(url, headers=auth_headers, json={"ended_at": None}).status_code == 422
    naive = datetime.now().replace(tzinfo=None).isoformat()
    assert client.patch(url, headers=auth_headers, json={"ended_at": naive}).status_code == 422


def test_set_and_clear_session_intent(client, auth_headers):
    session = _start(client, auth_headers)
    url = f"/sessions/{session['id']}"
    resp = client.patch(url, headers=auth_headers, json={"session_intent_topic": " space "})
    assert resp.json()["session_intent_topic"] == "space"
    assert resp.json()["ended_at"] is None  # untouched

    resp = client.patch(url, headers=auth_headers, json={"session_intent_topic": None})
    assert resp.json()["session_intent_topic"] is None


def test_get_session(client, auth_headers):
    session = _start(client, auth_headers, route_type="trip")
    resp = client.get(f"/sessions/{session['id']}", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json() == session


def test_unknown_session_404(client, auth_headers):
    url = f"/sessions/{uuid.uuid4()}"
    assert client.get(url, headers=auth_headers).status_code == 404
    assert client.patch(url, headers=auth_headers, json={}).status_code == 404


def test_other_users_session_403(client, auth_headers, other_auth_headers):
    session = _start(client, auth_headers)
    other_headers = other_auth_headers
    url = f"/sessions/{session['id']}"
    assert client.get(url, headers=other_headers).status_code == 403
    resp = client.patch(url, headers=other_headers, json={"session_intent_topic": "x"})
    assert resp.status_code == 403


def test_sessions_require_auth(client):
    assert client.post("/sessions", json={}).status_code == 401
