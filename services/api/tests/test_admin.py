import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from podtok_api.cli import main as admin_cli
from podtok_core.db import (
    EnrichmentStatus,
    Episode,
    ModerationStatus,
    ReviewStatus,
    Segment,
    SegmentPool,
    Show,
    Transcript,
    User,
)

T0 = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def admin_headers(client, db, auth_headers):
    user_id = client.get("/me", headers=auth_headers).json()["id"]
    db.execute(update(User).where(User.id == uuid.UUID(user_id)).values(is_admin=True))
    db.flush()
    return auth_headers


def _episode(db, *, top_show=False, words=None):
    show = Show(rss_url=f"https://example.com/{uuid.uuid4()}.xml", title="Show", top_show=top_show)
    db.add(show)
    db.flush()
    ep = Episode(
        show_id=show.id,
        guid=str(uuid.uuid4()),
        title="Episode",
        audio_url=f"https://cdn.example.com/{uuid.uuid4()}.mp3",
    )
    db.add(ep)
    db.flush()
    if words is None:
        words = [
            {"word": f"w{i}", "start_ms": i * 500, "end_ms": i * 500 + 400, "speaker": "S1"}
            for i in range(400)
        ]
    db.add(Transcript(episode_id=ep.id, words=words))
    db.flush()
    return ep


def _segment(db, ep=None, *, minutes_ago=0, **kw):
    ep = ep or _episode(db)
    values = {
        "start_ms": 10_000,
        "end_ms": 70_000,
        "title": "Clip",
        "enrich_status": EnrichmentStatus.DONE,
        "moderation_status": ModerationStatus.DONE,
        "review_flags": ["moderation:hate"],
        "moderation": {"hate": {"score": 0.8, "evidence": "quote"}},
        "topics": ["science"],
        "created_at": T0 - timedelta(minutes=minutes_ago),
    }
    values.update(kw)
    values["duration_ms"] = values["end_ms"] - values["start_ms"]
    seg = Segment(episode_id=ep.id, **values)
    db.add(seg)
    db.flush()
    return seg


def _reload(db, seg):
    db.expire_all()
    return db.get(Segment, seg.id)


# --- access --------------------------------------------------------------------------


def test_requires_an_admin(client, auth_headers):
    seg_path = f"/admin/segments/{uuid.uuid4()}"
    for method, path in [
        ("GET", "/admin/review-queue"),
        ("GET", seg_path),
        ("POST", seg_path + "/review"),
    ]:
        assert client.request(method, path).status_code == 401
        body = {"decision": "approved"} if method == "POST" else None
        resp = client.request(method, path, headers=auth_headers, json=body)
        assert resp.status_code == 403 and resp.json()["detail"] == "Admin access required"


# --- queue ---------------------------------------------------------------------------


def test_queue_lists_flagged_segments_top_shows_first(client, db, admin_headers):
    old = _segment(db, minutes_ago=30)
    new = _segment(db, minutes_ago=5)
    top = _segment(db, _episode(db, top_show=True), minutes_ago=1, review_flags=["top_show"])
    failed = _segment(
        db,
        minutes_ago=20,
        moderation_status=ModerationStatus.FAILED,
        review_flags=[],
        moderation=None,
    )
    # Not in the queue: still in the pipeline, already decided.
    _segment(db, moderation_status=ModerationStatus.PENDING, review_flags=[])
    _segment(db, moderation_status=ModerationStatus.PROCESSING, review_flags=[])
    _segment(db, review_status=ReviewStatus.APPROVED, review_flags=[])
    _segment(db, review_status=ReviewStatus.REJECTED)

    resp = client.get("/admin/review-queue", headers=admin_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 4
    assert [i["id"] for i in body["items"]] == [str(s.id) for s in (top, old, failed, new)]
    first = body["items"][0]
    assert first["top_show"] is True and first["review_flags"] == ["top_show"]
    assert first["show_title"] == "Show" and first["episode_title"] == "Episode"
    assert first["audio_url"].startswith("https://cdn.example.com/")
    assert (first["start_ms"], first["end_ms"], first["duration_ms"]) == (10_000, 70_000, 60_000)
    # Words with midpoints in [10 s, 70 s): w20..w139; the excerpt is the first 80.
    assert first["excerpt"].startswith("w20 w21 ") and first["excerpt"].endswith("w99 …")
    assert first["can_approve"] is True and first["topics"] == ["science"]
    # A failed check is shown as a reason even when the worker died before recording one.
    assert body["items"][2]["review_flags"] == ["moderation_failed"]


def test_queue_pagination(client, db, admin_headers):
    ids = [str(_segment(db, minutes_ago=10 - i).id) for i in range(5)]
    page = client.get(
        "/admin/review-queue", params={"limit": 2, "offset": 2}, headers=admin_headers
    ).json()
    assert page["total"] == 5 and [i["id"] for i in page["items"]] == ids[2:4]
    assert (
        client.get("/admin/review-queue", params={"limit": 0}, headers=admin_headers).status_code
        == 422
    )


def test_segment_detail_has_full_transcript(client, db, admin_headers):
    seg = _segment(db)
    body = client.get(f"/admin/segments/{seg.id}", headers=admin_headers).json()
    words = body["transcript"].split()
    assert words[0] == "w20" and words[-1] == "w139" and len(words) == 120
    assert body["moderation"] == {"hate": {"score": 0.8, "evidence": "quote"}}
    assert client.get(f"/admin/segments/{uuid.uuid4()}", headers=admin_headers).status_code == 404


def test_segment_without_transcript(client, db, admin_headers):
    seg = _segment(db, _episode(db, words=[]))
    body = client.get(f"/admin/segments/{seg.id}", headers=admin_headers).json()
    assert body["transcript"] == "" and body["excerpt"] == ""


# --- decisions -----------------------------------------------------------------------


def test_approve(client, db, admin_headers):
    admin_id = client.get("/me", headers=admin_headers).json()["id"]
    seg = _segment(db, pool=SegmentPool.MAIN)  # pool is reset: approval enters the test pool
    resp = client.post(
        f"/admin/segments/{seg.id}/review",
        json={"decision": "approved", "notes": "  quoted to condemn it  "},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["review_status"] == "approved" and body["pool"] == "test"
    assert body["reviewed_by"] == admin_id and body["review_notes"] == "quoted to condemn it"
    seg = _reload(db, seg)
    assert seg.review_status is ReviewStatus.APPROVED and seg.pool is SegmentPool.TEST
    assert seg.reviewed_at is not None
    assert client.get("/admin/review-queue", headers=admin_headers).json()["total"] == 0


def test_reject(client, db, admin_headers):
    seg = _segment(db)
    resp = client.post(
        f"/admin/segments/{seg.id}/review", json={"decision": "rejected"}, headers=admin_headers
    )
    assert resp.status_code == 200 and resp.json()["review_status"] == "rejected"
    seg = _reload(db, seg)
    assert seg.review_status is ReviewStatus.REJECTED and seg.review_notes is None
    assert client.get("/admin/review-queue", headers=admin_headers).json()["total"] == 0


def test_unenriched_segments_can_only_be_rejected(client, db, admin_headers):
    seg = _segment(db, enrich_status=EnrichmentStatus.FAILED, review_flags=["enrichment_failed"])
    item = client.get("/admin/review-queue", headers=admin_headers).json()["items"][0]
    assert item["can_approve"] is False
    path = f"/admin/segments/{seg.id}/review"
    resp = client.post(path, json={"decision": "approved"}, headers=admin_headers)
    assert resp.status_code == 409 and "enrichment is failed" in resp.json()["detail"]
    assert _reload(db, seg).review_status is ReviewStatus.PENDING
    resp = client.post(path, json={"decision": "rejected"}, headers=admin_headers)
    assert resp.status_code == 200


def test_a_later_decision_replaces_an_earlier_one(client, db, admin_headers):
    # Approved automatically, then graduated to main; re-approving keeps it in main.
    seg = _segment(db, review_status=ReviewStatus.APPROVED, pool=SegmentPool.MAIN)
    path = f"/admin/segments/{seg.id}/review"
    body = client.post(path, json={"decision": "approved"}, headers=admin_headers).json()
    assert body["pool"] == "main"
    body = client.post(path, json={"decision": "rejected"}, headers=admin_headers).json()
    assert body["review_status"] == "rejected"
    body = client.post(path, json={"decision": "approved"}, headers=admin_headers).json()
    assert body["review_status"] == "approved" and body["pool"] == "test"


def test_bad_decisions(client, db, admin_headers):
    seg = _segment(db)
    path = f"/admin/segments/{seg.id}/review"
    assert client.post(path, json={"decision": "maybe"}, headers=admin_headers).status_code == 422
    too_long = {"decision": "rejected", "notes": "x" * 2001}
    assert client.post(path, json=too_long, headers=admin_headers).status_code == 422
    missing = f"/admin/segments/{uuid.uuid4()}/review"
    assert (
        client.post(missing, json={"decision": "rejected"}, headers=admin_headers).status_code
        == 404
    )


# --- the page ------------------------------------------------------------------------


def test_review_page(client):
    resp = client.get("/admin/review")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/html")
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    html = resp.text
    assert "/admin/review-queue" in html and "/auth/signin" in html
    assert "innerHTML" not in html  # podcast text is only ever set as textContent


# --- podtok-admin --------------------------------------------------------------------


def test_admin_cli(db, monkeypatch, capsys):
    from contextlib import contextmanager

    import podtok_api.cli as cli

    @contextmanager
    def scope():
        yield db
        db.flush()

    monkeypatch.setattr(cli, "session_scope", scope)
    email = f"{uuid.uuid4().hex}@example.com"
    a = User(auth_provider="email", auth_id=email, email=email)
    db.add(a)
    db.flush()
    assert admin_cli(["grant", email.upper()]) == 0
    assert db.get(User, a.id).is_admin
    assert admin_cli(["list"]) == 0 and email in capsys.readouterr().out

    # A second account claiming the same email: refuse to guess which one.
    b = User(auth_provider="google", auth_id="g-1", email=email)
    db.add(b)
    db.flush()
    assert admin_cli(["revoke", email]) == 1
    assert "pass the user id" in capsys.readouterr().out
    assert admin_cli(["revoke", str(a.id)]) == 0
    assert not db.get(User, a.id).is_admin and not db.get(User, b.id).is_admin
    assert admin_cli(["grant", "nobody@example.com"]) == 1
