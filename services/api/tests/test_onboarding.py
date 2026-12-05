import uuid

import pytest
from sqlalchemy import select

from podtok_api.opml import OpmlError, feed_url_variants, parse_opml_feed_urls
from podtok_core.db import (
    InterestSource,
    Show,
    ShowTopic,
    Topic,
    User,
    UserInterest,
    UserSubscription,
)


def _topic_ids(db, *slugs: str) -> list[int]:
    rows = dict(db.execute(select(Topic.slug, Topic.id).where(Topic.slug.in_(slugs))).all())
    return [rows[s] for s in slugs]


def _opml(*urls: str) -> bytes:
    outlines = "\n".join(
        f'<outline type="rss" text="Show {i}" xmlUrl="{u}"/>' for i, u in enumerate(urls)
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<opml version="2.0"><head><title>Subscriptions</title></head>
<body><outline text="feeds">{outlines}</outline></body></opml>""".encode()


def _show(db, rss_url: str, *topic_slugs: str) -> Show:
    show = Show(rss_url=rss_url, title="Show", rights_allows_segmentation=True)
    db.add(show)
    db.flush()
    for topic_id in _topic_ids(db, *topic_slugs):
        db.add(ShowTopic(show_id=show.id, topic_id=topic_id))
    db.flush()
    return show


def _user(db, headers, client) -> User:
    return db.get(User, uuid.UUID(client.get("/me", headers=headers).json()["id"]))


def _interests(db, user: User) -> dict[int, tuple[float, InterestSource]]:
    rows = db.scalars(select(UserInterest).where(UserInterest.user_id == user.id))
    return {r.topic_id: (r.weight, r.source) for r in rows}


# --- GET /topics ---------------------------------------------------------------------


def test_list_topics(client):
    resp = client.get("/topics")
    assert resp.status_code == 200
    topics = resp.json()
    assert len(topics) == 20
    assert all(t["parent_id"] is None for t in topics)
    assert {"id", "slug", "name", "parent_id"} == set(topics[0])
    assert "True Crime" in {t["name"] for t in topics}


# --- POST /onboarding ----------------------------------------------------------------


def test_onboarding_saves_topics_and_family_mode(client, db, auth_headers):
    ids = _topic_ids(db, "science", "history", "comedy")
    resp = client.post(
        "/onboarding", headers=auth_headers, data={"topic_ids": ids, "family_mode": "true"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["topic_ids"] == sorted(ids)
    assert body["family_mode"] is True
    assert body["onboarding_completed"] is True
    assert body["subscription_import"] is None

    user = _user(db, auth_headers, client)
    assert user.family_mode is True and user.onboarding_completed is True
    assert _interests(db, user) == {i: (1.0, InterestSource.ONBOARDING) for i in ids}

    assert client.get("/onboarding", headers=auth_headers).json()["topic_ids"] == sorted(ids)


def test_onboarding_can_be_skipped(client, db, auth_headers):
    resp = client.post("/onboarding", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["topic_ids"] == []
    assert resp.json()["onboarding_completed"] is True
    assert resp.json()["family_mode"] is False


def test_reposting_replaces_onboarding_topics_but_keeps_implicit(client, db, auth_headers):
    user = _user(db, auth_headers, client)
    science, history, comedy, sports = _topic_ids(db, "science", "history", "comedy", "sports")
    db.add(UserInterest(user_id=user.id, topic_id=sports, weight=0.3, source="implicit"))
    db.flush()

    client.post("/onboarding", headers=auth_headers, data={"topic_ids": [science, history]})
    client.post("/onboarding", headers=auth_headers, data={"topic_ids": [history, comedy]})

    db.expire_all()
    assert _interests(db, user) == {
        history: (1.0, InterestSource.ONBOARDING),
        comedy: (1.0, InterestSource.ONBOARDING),
        sports: (0.3, InterestSource.IMPLICIT),
    }


def test_choosing_an_implicit_topic_makes_it_explicit(client, db, auth_headers):
    user = _user(db, auth_headers, client)
    (science,) = _topic_ids(db, "science")
    db.add(UserInterest(user_id=user.id, topic_id=science, weight=0.2, source="implicit"))
    db.flush()
    client.post("/onboarding", headers=auth_headers, data={"topic_ids": [science]})
    db.expire_all()
    assert _interests(db, user) == {science: (1.0, InterestSource.ONBOARDING)}


def test_onboarding_rejects_unknown_topic(client, auth_headers):
    resp = client.post("/onboarding", headers=auth_headers, data={"topic_ids": [999_999]})
    assert resp.status_code == 400
    assert "999999" in resp.json()["detail"]


def test_onboarding_requires_auth(client):
    assert client.post("/onboarding").status_code == 401
    assert client.get("/onboarding").status_code == 401


def test_opml_import_subscribes_and_adds_show_topics(client, db, auth_headers):
    a = _show(db, f"https://feeds.example.com/{uuid.uuid4()}", "business", "finance")
    b = _show(db, f"https://feeds.example.com/{uuid.uuid4()}/", "science")
    unknown = f"https://elsewhere.example.com/{uuid.uuid4()}.xml"
    # Different spelling of a's URL (http, upper-case host, trailing slash); b without slash.
    a_alt = a.rss_url.replace("https://feeds.example.com", "http://FEEDS.example.com") + "/"
    b_alt = b.rss_url.rstrip("/")
    (business, finance, science, history) = _topic_ids(
        db, "business", "finance", "science", "history"
    )

    resp = client.post(
        "/onboarding",
        headers=auth_headers,
        data={"topic_ids": [science, history]},
        files={"opml_file": ("subs.opml", _opml(a_alt, b_alt, unknown), "text/x-opml")},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["subscription_import"] == {
        "feeds_in_file": 3,
        "matched_shows": 2,
        "unmatched_feed_urls": [unknown],
    }
    assert body["subscribed_shows"] == 2
    # Only explicitly chosen topics are reported as selected.
    assert body["topic_ids"] == sorted([science, history])

    user = _user(db, auth_headers, client)
    subs = set(
        db.scalars(select(UserSubscription.show_id).where(UserSubscription.user_id == user.id))
    )
    assert subs == {a.id, b.id}
    interests = _interests(db, user)
    assert interests[business] == (0.5, InterestSource.ONBOARDING)
    assert interests[finance] == (0.5, InterestSource.ONBOARDING)
    assert interests[science] == (1.0, InterestSource.ONBOARDING)  # chosen beats subscription
    assert interests[history] == (1.0, InterestSource.ONBOARDING)

    # Importing the same file again is idempotent.
    again = client.post(
        "/onboarding",
        headers=auth_headers,
        data={"topic_ids": [science, history]},
        files={"opml_file": ("subs.opml", _opml(a_alt, b_alt), "text/x-opml")},
    )
    assert again.json()["subscribed_shows"] == 2


def test_reposting_without_a_file_keeps_subscription_topics(client, db, auth_headers):
    """Settings re-posts the chosen topics only; topics from subscriptions must survive."""
    show = _show(db, f"https://feeds.example.com/{uuid.uuid4()}", "business")
    (business, science, history) = _topic_ids(db, "business", "science", "history")
    client.post(
        "/onboarding",
        headers=auth_headers,
        data={"topic_ids": [science, business]},
        files={"opml_file": ("subs.opml", _opml(show.rss_url), "text/x-opml")},
    )
    user = _user(db, auth_headers, client)
    assert _interests(db, user)[business] == (1.0, InterestSource.ONBOARDING)

    # Settings: drop business and science, add history. No file.
    resp = client.post("/onboarding", headers=auth_headers, data={"topic_ids": [history]})
    assert resp.status_code == 200
    assert resp.json()["topic_ids"] == [history]
    assert resp.json()["subscribed_shows"] == 1
    db.expire_all()
    interests = _interests(db, user)
    assert interests[history] == (1.0, InterestSource.ONBOARDING)
    assert interests[business] == (0.5, InterestSource.ONBOARDING)  # back to the subscription
    assert science not in interests


@pytest.mark.parametrize(
    "content",
    [b"this is not xml", b"<rss><channel/></rss>", b"x" * 1_000_001],
    ids=["not-xml", "not-opml", "too-large"],
)
def test_bad_opml_returns_400_and_changes_nothing(client, db, auth_headers, content):
    resp = client.post(
        "/onboarding",
        headers=auth_headers,
        data={"family_mode": "true"},
        files={"opml_file": ("subs.opml", content, "text/x-opml")},
    )
    assert resp.status_code == 400
    assert _user(db, auth_headers, client).onboarding_completed is False


# --- OPML parsing --------------------------------------------------------------------


def test_parse_opml_dedupes_and_skips_non_http():
    data = _opml(
        "https://a.example.com/feed",
        "https://a.example.com/feed",
        "file:///etc/passwd",
        "https://b.example.com/rss",
    )
    assert parse_opml_feed_urls(data) == ["https://a.example.com/feed", "https://b.example.com/rss"]


def test_parse_opml_refuses_entity_expansion():
    bomb = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;">]>
<opml><body><outline xmlUrl="https://x.example.com/&lol2;"/></body></opml>"""
    with pytest.raises(OpmlError):
        parse_opml_feed_urls(bomb)


def test_feed_url_variants():
    variants = feed_url_variants("https://Feeds.Example.com/show/")
    assert "http://feeds.example.com/show" in variants
    assert "https://feeds.example.com/show/" in variants
