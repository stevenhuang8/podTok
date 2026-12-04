import uuid
from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from podtok_core.db import (
    EMBEDDING_DIM,
    Base,
    DriveSession,
    Episode,
    EventType,
    InterestSource,
    LibraryItem,
    ListenerEmbedding,
    PlaybackEvent,
    ReviewStatus,
    Segment,
    SegmentPool,
    Show,
    ShowTopic,
    Topic,
    Transcript,
    User,
    UserInterest,
    UserSubscription,
)


def _vec(*leading: float) -> list[float]:
    """Embedding with the given leading values, zero-padded to EMBEDDING_DIM."""
    return list(leading) + [0.0] * (EMBEDDING_DIM - len(leading))


def _show_with_episode(db) -> tuple[Show, Episode]:
    show = Show(rss_url=f"https://example.com/{uuid.uuid4()}.xml", title="Show")
    episode = Episode(
        show=show, guid=str(uuid.uuid4()), title="Ep", audio_url="https://example.com/a.mp3"
    )
    db.add_all([show, episode])
    db.flush()
    return show, episode


def test_models_match_migrations(migrated_engine):
    """Fails if a model changed without a new Alembic migration."""
    with migrated_engine.connect() as conn:
        diff = compare_metadata(
            MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata
        )
    assert diff == []


def test_pgvector_extension_installed(migrated_engine):
    with migrated_engine.connect() as conn:
        assert conn.scalar(text("SELECT extname FROM pg_extension WHERE extname='vector'"))


def test_insert_row_in_every_table(db):
    user = User(auth_provider="email", auth_id="a@example.com", email="a@example.com")
    topic = Topic(slug="test-astronomy", name="Astronomy")
    show, episode = _show_with_episode(db)
    db.add_all([user, topic])
    db.flush()

    segment = Segment(
        episode=episode,
        start_ms=0,
        end_ms=300_000,
        duration_ms=300_000,
        topics=["science"],
        embedding=_vec(1.0),
    )
    session = DriveSession(user_id=user.id, route_type="commute")
    db.add_all(
        [
            UserInterest(user=user, topic=topic, source=InterestSource.ONBOARDING),
            Transcript(
                episode=episode,
                words=[{"word": "hi", "start_ms": 0, "end_ms": 200, "speaker": "S1"}],
            ),
            segment,
            session,
            LibraryItem(user_id=user.id, episode_id=episode.id),
            ListenerEmbedding(user_id=user.id, vector=_vec(0.5)),
            ShowTopic(show_id=show.id, topic_id=topic.id),
            UserSubscription(user_id=user.id, show_id=show.id),
        ]
    )
    db.flush()
    db.add(
        PlaybackEvent(
            id=uuid.uuid4(),
            session_id=session.id,
            user_id=user.id,
            segment_id=segment.id,
            type=EventType.SKIP,
            seconds_played=12.5,
            vehicle_moving=True,
            ts=datetime.now(UTC),
        )
    )
    db.flush()

    db.expire_all()
    stored = db.get(Segment, segment.id)
    assert stored.review_status is ReviewStatus.PENDING
    assert stored.pool is SegmentPool.TEST
    assert stored.listen_count == 0
    assert len(stored.embedding) == EMBEDDING_DIM
    assert db.get(User, user.id).family_mode is False


def test_foreign_keys_are_enforced(db):
    db.add(Episode(show_id=uuid.uuid4(), guid="orphan", title="x", audio_url="u"))
    with pytest.raises(IntegrityError):
        db.flush()


def test_segment_range_check(db):
    _, episode = _show_with_episode(db)
    db.add(Segment(episode=episode, start_ms=10, end_ms=5, duration_ms=-5))
    with pytest.raises(IntegrityError):
        db.flush()


def test_deleting_show_cascades_to_episodes_and_segments(db):
    show, episode = _show_with_episode(db)
    db.add(Segment(episode=episode, start_ms=0, end_ms=1000, duration_ms=1000))
    db.flush()
    db.execute(text("DELETE FROM shows WHERE id = :id"), {"id": show.id})
    assert db.scalar(select(Segment).where(Segment.episode_id == episode.id)) is None


def test_nearest_neighbour_search_uses_hnsw_index(db):
    _, episode = _show_with_episode(db)
    servable = {"review_status": ReviewStatus.APPROVED, "audio_url": "https://x/s.opus"}
    near = Segment(
        episode=episode, start_ms=0, end_ms=1, duration_ms=1, embedding=_vec(1, 0.1), **servable
    )
    far = Segment(
        episode=episode, start_ms=1, end_ms=2, duration_ms=1, embedding=_vec(0, 1), **servable
    )
    mid = Segment(
        episode=episode, start_ms=2, end_ms=3, duration_ms=1, embedding=_vec(1, 1), **servable
    )
    db.add_all([near, far, mid])
    db.flush()

    query = _vec(1.0)
    ranked = db.scalars(
        select(Segment.id).order_by(Segment.embedding.cosine_distance(query)).limit(3)
    ).all()
    assert ranked == [near.id, mid.id, far.id]

    # The HNSW index is partial (servable segments only, task 10): a query repeating its
    # predicate can use it.
    db.execute(text("SET LOCAL enable_seqscan = off"))
    db.execute(text("DROP INDEX ix_segments_review_status_pool"))  # rolled back
    plan = db.execute(
        text(
            "EXPLAIN SELECT id FROM segments "
            "WHERE review_status = 'approved' AND audio_url IS NOT NULL "
            "ORDER BY embedding <=> CAST(:q AS vector) LIMIT 10"
        ),
        {"q": str(query)},
    ).scalars()
    assert any("ix_segments_embedding_servable_hnsw" in line for line in plan)


def test_downgrade_removes_everything_then_upgrade_restores(alembic_config, migrated_engine):
    command.downgrade(alembic_config, "base")
    with migrated_engine.connect() as conn:
        assert set(inspect(conn).get_table_names()) <= {"alembic_version"}
        enums = conn.scalars(text("SELECT typname FROM pg_type WHERE typtype = 'e'")).all()
        assert enums == []
    command.upgrade(alembic_config, "head")
    with migrated_engine.connect() as conn:
        assert "segments" in inspect(conn).get_table_names()


def test_top_level_topics_are_seeded(db):
    slugs = set(db.scalars(select(Topic.slug).where(Topic.parent_id.is_(None))))
    assert len(slugs) >= 20
    assert {"business", "science", "true-crime", "comedy"} <= slugs
