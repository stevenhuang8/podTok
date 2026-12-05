"""Feed generation (task 16): candidate retrieval, a heuristic score, and rerank rules.

    ranker = FeedRanker()          # one per process: it caches topic embeddings
    result = ranker.generate(session, user_id, session_id=..., exclude=..., limit=10)

The caller commits: generating a feed may refresh the listener's row in
`listener_embeddings` (a 5-minute cache).

**Servable** here means approved, with segment audio and a spoken intro, not needing
visuals, and (in family mode) not explicit. The feed never offers a segment the listener
finished, marked "not for me", or already met in this drive session, nor any id in
`exclude` (what the client already holds).

1. **Listener embedding:** the mean of completed segments' embeddings weighted by seconds
   played, blended with the mean of the listener's interest-topic embeddings (weighted by
   interest weight). History takes over as it grows: its share is n / (n + 5) for n
   completions. A topic's embedding is the mean of its servable segments' embeddings.
2. **Candidates** (up to 200): ANN nearest to the listener (100), popular by listen_count
   from the main pool, or the test pool while main is empty (50), the newest segments
   of subscribed shows (30), and a random 20 from the test pool or with listen_count < 1000.
3. **Score:** topic match + session skip penalty + not-for-me penalty + freshness +
   popularity (see `score`).
4. **Rerank:** greedy by score. No two consecutive segments from one show; at most two per
   primary topic in the top 10; slots 3, 9, 15, ... go to exploration candidates.
"""

import time
import uuid
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np
from pgvector.sqlalchemy import Vector
from sqlalchemy import Select, String, func, literal_column, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from podtok_core.db import (
    EMBEDDING_DIM,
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
from podtok_ranking.retrieval import nearest_segments

# Retrieval sizes per source (200 in total).
ANN_K = 100
POPULAR_K = 50
SUBSCRIPTIONS_K = 30
EXPLORATION_K = 20
EXPLORATION_MAX_LISTENS = 1000

# Listener embedding.
LISTENER_TTL = timedelta(minutes=5)
HISTORY_LIMIT = 200  # most recent completions used
HISTORY_HALF = 5  # completions at which history and interests weigh the same
TOPIC_EMBEDDINGS_TTL_S = 600.0

# Score.
SKIP_PENALTY = -1.0
NOT_FOR_ME_PENALTY = -10.0
NOT_FOR_ME_SIMILARITY = 0.85  # cosine at or above which a segment counts as "similar"
FRESH_WITHIN = timedelta(days=7)
FRESH_BONUS = 0.1
POPULARITY_WEIGHT = 0.5
POPULARITY_SCALE = 1000  # listens at which the popularity term reaches its cap

# Rerank.
DIVERSITY_WINDOW = 10
MAX_PER_TOPIC = 2
EXPLORATION_EVERY = 6
EXPLORATION_SLOT = 2  # 0-based: slots 3, 9, 15, ... (1-based)


class Source:
    ANN = "ann"
    POPULAR = "popular"
    SUBSCRIPTIONS = "subscriptions"
    EXPLORATION = "exploration"


@dataclass
class Candidate:
    id: uuid.UUID
    episode_id: uuid.UUID
    show_id: uuid.UUID
    show_title: str
    artwork_url: str | None
    title: str | None
    topics: list[str]
    start_ms: int  # position in the episode
    end_ms: int
    duration_ms: int
    audio_url: str
    intro_audio_url: str
    listen_count: int
    pool: SegmentPool
    published_at: datetime | None
    embedding: np.ndarray  # unit length
    sources: set[str] = field(default_factory=set)
    score: float = 0.0
    parts: dict[str, float] = field(default_factory=dict)

    @property
    def primary_topic(self) -> str | None:
        return self.topics[0] if self.topics else None


@dataclass(frozen=True)
class FeedItem:
    id: uuid.UUID
    episode_id: uuid.UUID
    show_id: uuid.UUID
    show_title: str
    artwork_url: str | None
    title: str | None
    topics: list[str]
    start_ms: int  # position in the episode, for keep-going and library saves
    end_ms: int
    duration_ms: int
    audio_url: str
    intro_audio_url: str
    embedding: list[float]  # for on-device reranking after skips (task 22)
    score: float
    sources: list[str]  # which retrieval sources found it
    slot: str  # "ranked" or "exploration"


@dataclass
class FeedResult:
    items: list[FeedItem]
    listener: str  # what the listener embedding came from: history, interests, blend, none
    candidates: int
    timings_ms: dict[str, float] = field(default_factory=dict)


@dataclass
class Signals:
    """What the listener has done that shapes this feed."""

    seen: set[uuid.UUID] = field(default_factory=set)  # never offer again
    not_for_me: set[uuid.UUID] = field(default_factory=set)
    skipped_in_session: set[uuid.UUID] = field(default_factory=set)


def _unit(v: np.ndarray) -> np.ndarray | None:
    norm = float(np.linalg.norm(v))
    return v / norm if norm > 0 else None


def _servable(query: Select, *, family_mode: bool, exclude: Collection[uuid.UUID]) -> Select:
    query = query.where(
        Segment.review_status == ReviewStatus.APPROVED,
        Segment.audio_url.is_not(None),
        Segment.intro_audio_url.is_not(None),
        Segment.embedding.is_not(None),
        Segment.needs_visuals.is_(False),
    )
    if family_mode:
        query = query.where(Segment.explicit.is_(False))
    if exclude:
        query = query.where(Segment.id.not_in(list(exclude)))
    return query


class TopicEmbeddings:
    """Unit-length mean embedding per topic slug over servable segments, cached in-process."""

    def __init__(
        self, ttl_s: float = TOPIC_EMBEDDINGS_TTL_S, clock: Callable[[], float] = time.monotonic
    ):
        self.ttl_s = ttl_s
        self.clock = clock
        self._value: dict[str, np.ndarray] | None = None
        self._at = 0.0

    def get(self, session: Session) -> dict[str, np.ndarray]:
        if self._value is None or self.clock() - self._at > self.ttl_s:
            self._value = self.compute(session)
            self._at = self.clock()
        return self._value

    @staticmethod
    def compute(session: Session) -> dict[str, np.ndarray]:
        rows = session.execute(
            text(
                """
                SELECT t.slug, avg(s.embedding) AS mean
                FROM segments s CROSS JOIN LATERAL unnest(s.topics) AS t(slug)
                WHERE s.review_status = 'approved' AND s.audio_url IS NOT NULL
                  AND s.intro_audio_url IS NOT NULL AND s.embedding IS NOT NULL
                  AND NOT s.needs_visuals
                GROUP BY t.slug
                """
            ).columns(slug=String(), mean=Vector(EMBEDDING_DIM))
        ).all()
        out = {}
        for name, mean in rows:
            if (v := _unit(np.asarray(mean, dtype=np.float32))) is not None:
                out[name] = v
        return out


class FeedRanker:
    def __init__(
        self,
        topic_embeddings: TopicEmbeddings | None = None,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.topic_embeddings = topic_embeddings or TopicEmbeddings()
        self.now = now

    # --- entry point ---------------------------------------------------------------------

    def generate(
        self,
        session: Session,
        user_id: uuid.UUID,
        *,
        session_id: uuid.UUID | None = None,
        exclude: Collection[uuid.UUID] = (),
        limit: int = 10,
    ) -> FeedResult:
        timings: dict[str, float] = {}
        started = time.perf_counter()

        def lap(name: str) -> None:
            nonlocal started
            now = time.perf_counter()
            timings[name] = round((now - started) * 1000, 2)
            started = now

        user = session.get(User, user_id)
        if user is None:
            raise LookupError(f"no user {user_id}")
        signals = load_signals(session, user_id, session_id)
        interests = load_interests(session, user_id)
        topic_vectors = self.topic_embeddings.get(session)
        listener, listener_source = self.listener_embedding(
            session, user_id, interests, topic_vectors
        )
        lap("listener")

        excluded = set(exclude) | signals.seen | signals.not_for_me
        sources = retrieve(
            session, listener, user_id, family_mode=user.family_mode, exclude=excluded
        )
        lap("retrieve")

        candidates = load_candidates(session, sources)
        context = ScoreContext.load(
            session, signals, interests, topic_vectors, listener, now=self.now()
        )
        for c in candidates:
            score(c, context)
        picked = rerank(candidates, limit)
        lap("score_rerank")

        items = [
            FeedItem(
                id=c.id,
                episode_id=c.episode_id,
                show_id=c.show_id,
                show_title=c.show_title,
                artwork_url=c.artwork_url,
                title=c.title,
                topics=list(c.topics),
                start_ms=c.start_ms,
                end_ms=c.end_ms,
                duration_ms=c.duration_ms,
                audio_url=c.audio_url,
                intro_audio_url=c.intro_audio_url,
                embedding=[float(x) for x in c.embedding],
                score=round(c.score, 4),
                sources=sorted(c.sources),
                slot=slot,
            )
            for c, slot in picked
        ]
        return FeedResult(items, listener_source, len(candidates), timings)

    # --- listener embedding ----------------------------------------------------------------

    def listener_embedding(
        self,
        session: Session,
        user_id: uuid.UUID,
        interests: Sequence[tuple[str, float]],
        topic_vectors: dict[str, np.ndarray],
    ) -> tuple[np.ndarray | None, str]:
        """(vector, where it came from). Reuses the stored vector if under 5 minutes old."""
        cached = session.scalar(
            select(ListenerEmbedding.vector).where(
                ListenerEmbedding.user_id == user_id,
                ListenerEmbedding.updated_at > func.now() - LISTENER_TTL,
            )
        )
        if cached is not None:
            return np.asarray(cached, dtype=np.float32), "cached"

        history = session.execute(
            select(Segment.embedding, PlaybackEvent.seconds_played, Segment.duration_ms)
            .join(Segment, Segment.id == PlaybackEvent.segment_id)
            .where(
                PlaybackEvent.user_id == user_id,
                PlaybackEvent.type == EventType.COMPLETE,
                Segment.embedding.is_not(None),
            )
            .order_by(PlaybackEvent.ts.desc())
            .limit(HISTORY_LIMIT)
        ).all()
        history_vec = None
        if history:
            weights = np.array(
                [
                    played if played and played > 0 else duration / 1000
                    for _, played, duration in history
                ],
                dtype=np.float32,
            )
            vectors = np.stack([np.asarray(e, dtype=np.float32) for e, _, _ in history])
            history_vec = _unit(weights @ vectors)

        interest_vec = None
        known = [(topic_vectors[slug], w) for slug, w in interests if slug in topic_vectors]
        if known:
            interest_vec = _unit(sum(w * v for v, w in known))

        if history_vec is not None and interest_vec is not None:
            share = len(history) / (len(history) + HISTORY_HALF)
            vector, source = _unit(share * history_vec + (1 - share) * interest_vec), "blend"
        elif history_vec is not None:
            vector, source = history_vec, "history"
        elif interest_vec is not None:
            vector, source = interest_vec, "interests"
        else:
            return None, "none"
        if vector is None:  # history and interests exactly opposite
            return None, "none"

        stmt = insert(ListenerEmbedding).values(user_id=user_id, vector=vector.tolist())
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=["user_id"],
                set_={"vector": stmt.excluded.vector, "updated_at": func.now()},
            )
        )
        return vector, source


# --- signals and interests -----------------------------------------------------------------


def load_signals(session: Session, user_id: uuid.UUID, session_id: uuid.UUID | None) -> Signals:
    """Finished and not-for-me segments (ever), and everything met in this session."""
    lasting = PlaybackEvent.type.in_([EventType.COMPLETE, EventType.NOT_FOR_ME])
    in_session = (
        PlaybackEvent.session_id == session_id
        if session_id is not None
        else literal_column("false")
    )
    rows = session.execute(
        select(PlaybackEvent.segment_id, PlaybackEvent.type, in_session)
        .where(
            PlaybackEvent.user_id == user_id,
            PlaybackEvent.segment_id.is_not(None),
            or_(lasting, in_session),
        )
        .distinct()
    ).all()
    signals = Signals()
    for segment_id, kind, this_session in rows:
        signals.seen.add(segment_id)
        if kind is EventType.NOT_FOR_ME:
            signals.not_for_me.add(segment_id)
        if this_session and kind is EventType.SKIP:
            signals.skipped_in_session.add(segment_id)
    return signals


def load_interests(session: Session, user_id: uuid.UUID) -> list[tuple[str, float]]:
    return [
        (slug, float(weight))
        for slug, weight in session.execute(
            select(Topic.slug, UserInterest.weight)
            .join(Topic, Topic.id == UserInterest.topic_id)
            .where(UserInterest.user_id == user_id, UserInterest.weight > 0)
        )
    ]


# --- retrieval -----------------------------------------------------------------------------


def retrieve(
    session: Session,
    listener: np.ndarray | None,
    user_id: uuid.UUID,
    *,
    family_mode: bool,
    exclude: Collection[uuid.UUID],
) -> dict[uuid.UUID, set[str]]:
    """Candidate ids and the sources that found each."""
    found: dict[uuid.UUID, set[str]] = {}

    def add(ids, source: str) -> None:
        for sid in ids:
            found.setdefault(sid, set()).add(source)

    if listener is not None:
        neighbours = nearest_segments(
            session,
            listener,
            k=ANN_K,
            family_mode=family_mode,
            exclude_ids=exclude,
            require_intro=True,
        )
        add((n.segment_id for n in neighbours), Source.ANN)

    def servable(query: Select) -> Select:
        return _servable(query, family_mode=family_mode, exclude=exclude)

    for pool in (SegmentPool.MAIN, SegmentPool.TEST):
        popular = session.scalars(
            servable(select(Segment.id))
            .where(Segment.pool == pool)
            .order_by(Segment.listen_count.desc(), Segment.id)
            .limit(POPULAR_K)
        ).all()
        if popular:
            add(popular, Source.POPULAR)
            break

    subscribed = session.scalars(
        servable(select(Segment.id))
        .join(Episode, Episode.id == Segment.episode_id)
        .join(UserSubscription, UserSubscription.show_id == Episode.show_id)
        .where(UserSubscription.user_id == user_id)
        .order_by(Episode.published_at.desc().nulls_last(), Segment.start_ms, Segment.id)
        .limit(SUBSCRIPTIONS_K)
    ).all()
    add(subscribed, Source.SUBSCRIPTIONS)

    exploration = session.scalars(
        servable(select(Segment.id))
        .where(
            or_(
                Segment.pool == SegmentPool.TEST,
                Segment.listen_count < EXPLORATION_MAX_LISTENS,
            )
        )
        .order_by(func.random())
        .limit(EXPLORATION_K)
    ).all()
    add(exploration, Source.EXPLORATION)
    return found


def load_candidates(session: Session, sources: dict[uuid.UUID, set[str]]) -> list[Candidate]:
    """Candidate details. Two lookups by primary key (segments, then their episodes and
    shows) rather than one join, so the plan doesn't depend on table statistics."""
    if not sources:
        return []
    segments = session.execute(
        select(
            Segment.id,
            Segment.episode_id,
            Segment.title,
            Segment.topics,
            Segment.start_ms,
            Segment.end_ms,
            Segment.duration_ms,
            Segment.audio_url,
            Segment.intro_audio_url,
            Segment.listen_count,
            Segment.pool,
            Segment.embedding,
        ).where(Segment.id.in_(list(sources)))
    ).all()
    episodes = {
        row.id: row
        for row in session.execute(
            select(Episode.id, Episode.show_id, Episode.published_at, Show.title, Show.artwork_url)
            .join(Show, Show.id == Episode.show_id)
            .where(Episode.id.in_({s.episode_id for s in segments}))
        )
    }
    out = []
    for s in segments:
        embedding = _unit(np.asarray(s.embedding, dtype=np.float32))
        if embedding is None:
            continue
        ep = episodes[s.episode_id]
        out.append(
            Candidate(
                id=s.id,
                episode_id=s.episode_id,
                show_id=ep.show_id,
                show_title=ep.title,
                artwork_url=ep.artwork_url,
                title=s.title,
                topics=list(s.topics),
                start_ms=s.start_ms,
                end_ms=s.end_ms,
                duration_ms=s.duration_ms,
                audio_url=s.audio_url,
                intro_audio_url=s.intro_audio_url,
                listen_count=s.listen_count,
                pool=s.pool,
                published_at=ep.published_at,
                embedding=embedding,
                sources=sources[s.id],
            )
        )
    return out


# --- scoring -------------------------------------------------------------------------------


@dataclass
class ScoreContext:
    interests: list[tuple[float, np.ndarray]]  # (weight, unit topic embedding)
    listener: np.ndarray | None
    skipped_topics: set[str]
    not_for_me_shows: set[uuid.UUID]
    not_for_me_vectors: np.ndarray | None  # rows: unit embeddings
    now: datetime

    @classmethod
    def load(
        cls,
        session: Session,
        signals: Signals,
        interests: Sequence[tuple[str, float]],
        topic_vectors: dict[str, np.ndarray],
        listener: np.ndarray | None,
        *,
        now: datetime,
    ) -> "ScoreContext":
        skipped_topics: set[str] = set()
        if signals.skipped_in_session:
            for topics in session.scalars(
                select(Segment.topics).where(Segment.id.in_(list(signals.skipped_in_session)))
            ):
                skipped_topics.update(topics)
        shows: set[uuid.UUID] = set()
        vectors = []
        if signals.not_for_me:
            for show_id, embedding in session.execute(
                select(Episode.show_id, Segment.embedding)
                .join(Episode, Episode.id == Segment.episode_id)
                .where(Segment.id.in_(list(signals.not_for_me)))
            ):
                shows.add(show_id)
                if (
                    embedding is not None
                    and (v := _unit(np.asarray(embedding, dtype=np.float32))) is not None
                ):
                    vectors.append(v)
        return cls(
            interests=[(w, topic_vectors[s]) for s, w in interests if s in topic_vectors],
            listener=listener,
            skipped_topics=skipped_topics,
            not_for_me_shows=shows,
            not_for_me_vectors=np.stack(vectors) if vectors else None,
            now=now,
        )


def score(c: Candidate, ctx: ScoreContext) -> float:
    """Heuristic value of one candidate. Stores the total and its parts on the candidate.

    - topic_match: max over interests of cosine(segment, topic) * weight. Without
      interests (e.g. skipped onboarding), cosine(segment, listener) instead.
    - skip: -1 if it shares a topic with a segment skipped this session.
    - not_for_me: -10 if it's from a show the listener marked "not for me", or its
      embedding is within cosine 0.85 of a marked segment.
    - fresh: +0.1 if the episode came out in the last 7 days.
    - popularity: 0.5 * listen_count / 1000, capped at 0.5.
    """
    if ctx.interests:
        topic_match = max(float(c.embedding @ v) * w for w, v in ctx.interests)
    elif ctx.listener is not None:
        topic_match = float(c.embedding @ ctx.listener)
    else:
        topic_match = 0.0
    skip = SKIP_PENALTY if ctx.skipped_topics.intersection(c.topics) else 0.0
    not_for_me = 0.0
    if c.show_id in ctx.not_for_me_shows or (
        ctx.not_for_me_vectors is not None
        and float((ctx.not_for_me_vectors @ c.embedding).max()) >= NOT_FOR_ME_SIMILARITY
    ):
        not_for_me = NOT_FOR_ME_PENALTY
    fresh = (
        FRESH_BONUS
        if c.published_at is not None and ctx.now - c.published_at <= FRESH_WITHIN
        else 0.0
    )
    popularity = POPULARITY_WEIGHT * min(c.listen_count / POPULARITY_SCALE, 1.0)
    c.parts = {
        "topic_match": topic_match,
        "skip": skip,
        "not_for_me": not_for_me,
        "fresh": fresh,
        "popularity": popularity,
    }
    c.score = sum(c.parts.values())
    return c.score


# --- rerank --------------------------------------------------------------------------------


def rerank(candidates: Sequence[Candidate], limit: int) -> list[tuple[Candidate, str]]:
    """Greedy fill by score, applying the show, topic and exploration rules.

    Each slot takes the best remaining candidate that (1) isn't from the previous item's
    show and (2) within the top 10, doesn't give its primary topic a third slot. If nothing
    meets both, rule 2 is dropped, then rule 1, so the feed is never short while
    candidates remain. Exploration slots take the best remaining exploration candidate that
    meets rule 1 (and rule 2 if one does); with none, the slot is filled as usual.
    """
    remaining = sorted(candidates, key=lambda c: (-c.score, str(c.id)))
    out: list[tuple[Candidate, str]] = []
    topic_counts: Counter[str] = Counter()

    def fits(c: Candidate, pos: int, *, show: bool, topic: bool) -> bool:
        if show and out and out[-1][0].show_id == c.show_id:
            return False
        crowded = c.primary_topic is not None and topic_counts[c.primary_topic] >= MAX_PER_TOPIC
        return not (topic and pos < DIVERSITY_WINDOW and crowded)

    strict, relaxed = ((True, True), (True, False)), ((False, False),)

    def best(pool: Sequence[Candidate], pos: int, levels=strict + relaxed) -> Candidate | None:
        for show, topic in levels:
            for c in pool:
                if fits(c, pos, show=show, topic=topic):
                    return c
        return None

    for pos in range(limit):
        pick, slot = None, "ranked"
        if pos % EXPLORATION_EVERY == EXPLORATION_SLOT:
            explorers = [c for c in remaining if Source.EXPLORATION in c.sources]
            # Explorers only if one fits the show rule; else the slot is ranked as usual.
            if explorers and (pick := best(explorers, pos, strict)) is not None:
                slot = "exploration"
        if pick is None:
            pick = best(remaining, pos)
        if pick is None:
            break
        remaining.remove(pick)
        out.append((pick, slot))
        if pick.primary_topic is not None:
            topic_counts[pick.primary_topic] += 1
    return out
