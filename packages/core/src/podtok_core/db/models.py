"""SQLAlchemy models for every pod_tok table.

Shared by the API, ingestion workers and ranking jobs. Schema changes go through Alembic
(`packages/core/migrations`); run `make migrate` after pulling.
"""

import enum
import uuid
from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Text embedding size for segments and listeners (e.g. bge-small-en-v1.5).
# Changing it requires a migration and re-embedding every segment.
EMBEDDING_DIM = 384

# Deterministic constraint names so Alembic autogenerate produces stable migrations.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _pg_enum(enum_cls: type[enum.Enum], name: str) -> Enum:
    """Native Postgres enum stored by value (lowercase strings)."""
    return Enum(enum_cls, name=name, values_callable=lambda e: [m.value for m in e])


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class InterestSource(enum.StrEnum):
    ONBOARDING = "onboarding"
    IMPLICIT = "implicit"


class TranscriptStatus(enum.StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"
    # Back-catalog episode left out of the pipeline (beyond the per-show backlog cap).
    SKIPPED = "skipped"


class SegmentationStatus(enum.StrEnum):
    PENDING = "pending"  # waits for transcript_status = done
    PROCESSING = "processing"
    DONE = "done"  # may have produced zero segments (e.g. episode under 3 minutes)
    FAILED = "failed"


class EnrichmentStatus(enum.StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


class ModerationStatus(enum.StrEnum):
    PENDING = "pending"  # waits for enrichment to finish (done or failed)
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


class IntroStatus(enum.StrEnum):
    PENDING = "pending"  # waits for review_status = approved
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


class AudioStatus(enum.StrEnum):
    PENDING = "pending"  # waits for review_status = approved
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


class ReviewStatus(enum.StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class SegmentPool(enum.StrEnum):
    TEST = "test"  # new segments, served only in exploration slots
    MAIN = "main"  # graduated segments


class EventType(enum.StrEnum):
    SHOWN = "shown"
    INTRO_HEARD = "intro_heard"
    PLAY = "play"
    SKIP = "skip"
    COMPLETE = "complete"
    REWIND = "rewind"
    VOICE_COMMAND = "voice_command"
    NOT_FOR_ME = "not_for_me"
    MORE_LIKE_THIS = "more_like_this"
    KEEP_GOING = "keep_going"
    SAVE = "save"
    SURVEY_ANSWER = "survey_answer"
    DRIVE_START = "drive_start"
    DRIVE_END = "drive_end"


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _uuid_pk()
    auth_provider: Mapped[str] = mapped_column(String(32), nullable=False)
    auth_id: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    # bcrypt hash; set only for auth_provider="email".
    password_hash: Mapped[str | None] = mapped_column(String(128))
    family_mode: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    onboarding_completed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    # Admins can use the review tool (/admin/*). Granted with `podtok-admin grant EMAIL`.
    is_admin: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()

    interests: Mapped[list["UserInterest"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("uq_users_auth_provider_auth_id", "auth_provider", "auth_id", unique=True),
    )


class Topic(Base):
    __tablename__ = "topics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("topics.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created_at()

    parent: Mapped["Topic | None"] = relationship(remote_side=[id])


class UserInterest(Base):
    __tablename__ = "user_interests"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    topic_id: Mapped[int] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE"), primary_key=True
    )
    weight: Mapped[float] = mapped_column(Float, default=1.0, server_default=text("1.0"))
    source: Mapped[InterestSource] = mapped_column(
        _pg_enum(InterestSource, "interest_source"), nullable=False
    )

    user: Mapped[User] = relationship(back_populates="interests")
    topic: Mapped[Topic] = relationship()


class Show(Base):
    __tablename__ = "shows"

    id: Mapped[uuid.UUID] = _uuid_pk()
    rss_url: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    publisher: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    artwork_url: Mapped[str | None] = mapped_column(Text)
    # Content-rights gate: episodes of shows without this flag are never segmented.
    rights_allows_segmentation: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    # How the rights were confirmed (license tag, publisher agreement, ...), for audits.
    rights_note: Mapped[str | None] = mapped_column(Text)
    explicit: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # Top shows get human review of every segment.
    top_show: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = _created_at()

    # RSS polling state (conditional GET + failure tracking).
    feed_etag: Mapped[str | None] = mapped_column(Text)
    feed_last_modified: Mapped[str | None] = mapped_column(Text)
    last_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_fetch_failures: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0")
    )
    last_fetch_error: Mapped[str | None] = mapped_column(Text)

    episodes: Mapped[list["Episode"]] = relationship(back_populates="show")


class ShowTopic(Base):
    """Which top-level topics a show covers (curated at seeding or inferred from segments)."""

    __tablename__ = "show_topics"

    show_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("shows.id", ondelete="CASCADE"), primary_key=True
    )
    topic_id: Mapped[int] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class UserSubscription(Base):
    """A show the listener follows, e.g. from OPML import. Feeds the subscriptions source."""

    __tablename__ = "user_subscriptions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    show_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("shows.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = _created_at()


class Episode(Base):
    __tablename__ = "episodes"

    id: Mapped[uuid.UUID] = _uuid_pk()
    show_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("shows.id", ondelete="CASCADE"), nullable=False
    )
    # RSS item guid; only unique within a feed.
    guid: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    audio_url: Mapped[str] = mapped_column(Text, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    transcript_status: Mapped[TranscriptStatus] = mapped_column(
        _pg_enum(TranscriptStatus, "transcript_status"),
        default=TranscriptStatus.PENDING,
        server_default=TranscriptStatus.PENDING.value,
        nullable=False,
    )
    # Transcription bookkeeping: attempts so far, the last error, and when the current
    # attempt was claimed (to reclaim episodes stuck in "processing" after a crash).
    transcript_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    transcript_error: Mapped[str | None] = mapped_column(Text)
    transcript_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Segmentation (task 5): same bookkeeping as transcription.
    segment_status: Mapped[SegmentationStatus] = mapped_column(
        _pg_enum(SegmentationStatus, "segmentation_status"),
        default=SegmentationStatus.PENDING,
        server_default=SegmentationStatus.PENDING.value,
        nullable=False,
    )
    segment_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    segment_error: Mapped[str | None] = mapped_column(Text)
    segment_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()

    show: Mapped[Show] = relationship(back_populates="episodes")
    transcript: Mapped["Transcript | None"] = relationship(
        back_populates="episode", cascade="all, delete-orphan"
    )
    segments: Mapped[list["Segment"]] = relationship(back_populates="episode")

    __table_args__ = (
        UniqueConstraint("show_id", "guid", name="uq_episodes_show_id_guid"),
        Index("ix_episodes_show_id_published_at", "show_id", "published_at"),
        Index("ix_episodes_transcript_status", "transcript_status"),
        Index("ix_episodes_segment_status", "segment_status"),
    )


class Transcript(Base):
    __tablename__ = "transcripts"

    episode_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("episodes.id", ondelete="CASCADE"), primary_key=True
    )
    # [{"word": str, "start_ms": int, "end_ms": int, "speaker": str | None}, ...]
    words: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    language: Mapped[str | None] = mapped_column(String(16))
    # Which backend and model produced it, e.g. "deepgram:nova-3".
    engine: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()

    episode: Mapped[Episode] = relationship(back_populates="transcript")


class Segment(Base):
    __tablename__ = "segments"

    id: Mapped[uuid.UUID] = _uuid_pk()
    episode_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("episodes.id", ondelete="CASCADE"), nullable=False
    )
    start_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    end_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    topics: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), default=list, server_default=text("'{}'"), nullable=False
    )
    entities: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb"), nullable=False
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    explicit: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    needs_visuals: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    pace_wpm: Mapped[int | None] = mapped_column(Integer)
    loudness_lufs: Mapped[float | None] = mapped_column(Float)
    quality_score: Mapped[float | None] = mapped_column(Float)
    cut_quality_score: Mapped[float | None] = mapped_column(Float)
    review_status: Mapped[ReviewStatus] = mapped_column(
        _pg_enum(ReviewStatus, "review_status"),
        default=ReviewStatus.PENDING,
        server_default=ReviewStatus.PENDING.value,
        nullable=False,
    )
    pool: Mapped[SegmentPool] = mapped_column(
        _pg_enum(SegmentPool, "segment_pool"),
        default=SegmentPool.TEST,
        server_default=SegmentPool.TEST.value,
        nullable=False,
    )
    intro_text: Mapped[str | None] = mapped_column(Text)
    intro_audio_url: Mapped[str | None] = mapped_column(Text)
    audio_url: Mapped[str | None] = mapped_column(Text)
    listen_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Enrichment (task 6) bookkeeping, same pattern as the episode pipeline stages.
    enrich_status: Mapped[EnrichmentStatus] = mapped_column(
        _pg_enum(EnrichmentStatus, "enrichment_status"),
        default=EnrichmentStatus.PENDING,
        server_default=EnrichmentStatus.PENDING.value,
        nullable=False,
    )
    enrich_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    enrich_error: Mapped[str | None] = mapped_column(Text)
    enrich_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Safety checks (task 7). `moderation` holds {category: {"score": 0-1, "evidence": str}}.
    moderation_status: Mapped[ModerationStatus] = mapped_column(
        _pg_enum(ModerationStatus, "moderation_status"),
        default=ModerationStatus.PENDING,
        server_default=ModerationStatus.PENDING.value,
        nullable=False,
    )
    moderation_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    moderation_error: Mapped[str | None] = mapped_column(Text)
    moderation_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    moderation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Why the segment needs a human, e.g. "moderation:hate", "top_show", "needs_visuals".
    # Empty when it was auto-approved.
    review_flags: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), default=list, server_default=text("'{}'"), nullable=False
    )
    # Null reviewed_by with a reviewed_at means the safety checks approved it automatically.
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_notes: Mapped[str | None] = mapped_column(Text)
    # Spoken intro (task 8): intro_text and intro_audio_url above, plus bookkeeping.
    intro_duration_ms: Mapped[int | None] = mapped_column(Integer)
    intro_status: Mapped[IntroStatus] = mapped_column(
        _pg_enum(IntroStatus, "intro_status"),
        default=IntroStatus.PENDING,
        server_default=IntroStatus.PENDING.value,
        nullable=False,
    )
    intro_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    intro_error: Mapped[str | None] = mapped_column(Text)
    intro_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Segment audio file (task 9): audio_url above; loudness of the published file (the
    # source's is loudness_lufs), plus bookkeeping.
    audio_loudness_lufs: Mapped[float | None] = mapped_column(Float)
    audio_status: Mapped[AudioStatus] = mapped_column(
        _pg_enum(AudioStatus, "audio_status"),
        default=AudioStatus.PENDING,
        server_default=AudioStatus.PENDING.value,
        nullable=False,
    )
    audio_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    audio_error: Mapped[str | None] = mapped_column(Text)
    audio_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()

    episode: Mapped[Episode] = relationship(back_populates="segments")

    __table_args__ = (
        CheckConstraint("end_ms > start_ms", name="valid_range"),
        CheckConstraint("duration_ms = end_ms - start_ms", name="duration_matches_range"),
        Index("ix_segments_episode_id_start_ms", "episode_id", "start_ms"),
        Index("ix_segments_review_status_pool", "review_status", "pool"),
        Index("ix_segments_enrich_status", "enrich_status"),
        Index("ix_segments_moderation_status", "moderation_status"),
        Index("ix_segments_intro_status", "intro_status"),
        Index("ix_segments_audio_status", "audio_status"),
        # ANN over servable segments only (approved, audio published). A partial index keeps
        # pending and rejected segments out of the graph, so a query filtered the same way
        # gets its full LIMIT instead of losing rows to post-filtering. Queries must repeat
        # this predicate (podtok_ranking.retrieval does) for the planner to use it.
        Index(
            "ix_segments_embedding_servable_hnsw",
            "embedding",
            postgresql_using="hnsw",
            # ef_construction 128 (spec: 64): +1-2 points of recall for ~1.7x build time.
            postgresql_with={"m": 16, "ef_construction": 128},
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_where=text("review_status = 'approved' AND audio_url IS NOT NULL"),
        ),
        Index("ix_segments_topics_gin", "topics", postgresql_using="gin"),
    )


class DriveSession(Base):
    __tablename__ = "drive_sessions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expected_duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    route_type: Mapped[str | None] = mapped_column(String(32))  # e.g. commute, trip
    session_intent_topic: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (Index("ix_drive_sessions_user_id_started_at", "user_id", "started_at"),)


class PlaybackEvent(Base):
    """One listener action. `id` is generated on the device, so re-uploads are idempotent."""

    __tablename__ = "playback_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drive_sessions.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # Null for session-level events (drive_start, drive_end).
    segment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("segments.id", ondelete="SET NULL")
    )
    type: Mapped[EventType] = mapped_column(_pg_enum(EventType, "event_type"), nullable=False)
    position_ms: Mapped[int | None] = mapped_column(BigInteger)
    seconds_played: Mapped[float | None] = mapped_column(Float)
    vehicle_moving: Mapped[bool | None] = mapped_column(Boolean)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, default=dict, server_default=text("'{}'::jsonb"), nullable=False
    )
    received_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        Index("ix_playback_events_user_id_ts", "user_id", "ts"),
        Index("ix_playback_events_session_id", "session_id"),
        Index("ix_playback_events_segment_id_type", "segment_id", "type"),
    )


class LibraryItem(Base):
    __tablename__ = "library_items"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    episode_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("episodes.id", ondelete="CASCADE"), primary_key=True
    )
    position_ms: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    saved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ListenerEmbedding(Base):
    __tablename__ = "listener_embeddings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    vector: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class DailyMetric(Base):
    """One v1 success metric for one UTC day (written by the analytics job)."""

    __tablename__ = "daily_metrics"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    metric: Mapped[str] = mapped_column(String(64), primary_key=True)
    # Null when the metric has no denominator that day (e.g. no voice commands).
    value: Mapped[float | None] = mapped_column(Float)
    # Size of the denominator (sessions, shown segments, commands, cohort users, ...).
    sample_size: Mapped[int] = mapped_column(Integer, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_daily_metrics_metric_day", "metric", "day"),)


class FeedRequest(Base):
    """One GET /feed (task 17): what was served and how long it took, for metrics."""

    __tablename__ = "feed_requests"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("drive_sessions.id", ondelete="CASCADE")
    )
    segment_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), default=list, server_default=text("'{}'"), nullable=False
    )
    requested: Mapped[int] = mapped_column(Integer, nullable=False)  # the limit asked for
    candidates: Mapped[int | None] = mapped_column(Integer)  # null when served from cache
    # What the listener embedding came from: history, interests, blend, cached, none.
    listener: Mapped[str | None] = mapped_column(String(16))
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        Index("ix_feed_requests_created_at", "created_at"),
        Index("ix_feed_requests_user_id_created_at", "user_id", "created_at"),
    )


class LLMCache(Base):
    """LLM responses keyed by a hash of model + prompt, so re-runs don't pay twice."""

    __tablename__ = "llm_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 hex
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created_at()
