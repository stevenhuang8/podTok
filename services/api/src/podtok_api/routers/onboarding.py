"""Topic list and onboarding: interests, OPML subscription import, family mode."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from podtok_api.deps import CurrentUser, DbSession
from podtok_api.feed_cache import FeedCache, get_feed_cache, invalidate_user_feeds
from podtok_api.opml import MAX_OPML_BYTES, OpmlError, feed_url_variants, parse_opml_feed_urls
from podtok_core.db import (
    InterestSource,
    Show,
    ShowTopic,
    Topic,
    UserInterest,
    UserSubscription,
)

router = APIRouter(tags=["onboarding"])

SELECTED_TOPIC_WEIGHT = 1.0
SUBSCRIPTION_TOPIC_WEIGHT = 0.5


class TopicOut(BaseModel):
    id: int
    slug: str
    name: str
    parent_id: int | None

    model_config = {"from_attributes": True}


class SubscriptionImport(BaseModel):
    feeds_in_file: int
    matched_shows: int
    unmatched_feed_urls: list[str]


class OnboardingState(BaseModel):
    topic_ids: list[int]
    family_mode: bool
    onboarding_completed: bool
    subscribed_shows: int
    subscription_import: SubscriptionImport | None = None


@router.get("/topics")
def list_topics(db: DbSession) -> list[TopicOut]:
    topics = db.scalars(select(Topic).order_by(Topic.parent_id.nulls_first(), Topic.name))
    return [TopicOut.model_validate(t) for t in topics]


def _state(db: DbSession, user: CurrentUser) -> OnboardingState:
    topic_ids = db.scalars(
        select(UserInterest.topic_id)
        .where(
            UserInterest.user_id == user.id,
            UserInterest.source == InterestSource.ONBOARDING,
            UserInterest.weight >= SELECTED_TOPIC_WEIGHT,
        )
        .order_by(UserInterest.topic_id)
    ).all()
    subscribed = db.scalar(
        select(func.count())
        .select_from(UserSubscription)
        .where(UserSubscription.user_id == user.id)
    )
    return OnboardingState(
        topic_ids=list(topic_ids),
        family_mode=user.family_mode,
        onboarding_completed=user.onboarding_completed,
        subscribed_shows=subscribed or 0,
    )


@router.get("/onboarding")
def get_onboarding(db: DbSession, user: CurrentUser) -> OnboardingState:
    return _state(db, user)


def _read_opml(opml_file: UploadFile) -> list[str]:
    data = opml_file.file.read(MAX_OPML_BYTES + 1)
    try:
        return parse_opml_feed_urls(data)
    except OpmlError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None


def _match_shows(db: DbSession, feed_urls: list[str]) -> tuple[list[uuid.UUID], list[str]]:
    """Return (matched show ids, feed URLs that matched no show)."""
    variant_to_url = {v: url for url in feed_urls for v in feed_url_variants(url)}
    if not variant_to_url:
        return [], []
    rows = db.execute(select(Show.id, Show.rss_url).where(Show.rss_url.in_(variant_to_url))).all()
    matched_urls = {variant_to_url[rss_url] for _, rss_url in rows}
    show_ids = list(dict.fromkeys(show_id for show_id, _ in rows))
    return show_ids, [u for u in feed_urls if u not in matched_urls]


@router.post("/onboarding")
def complete_onboarding(
    db: DbSession,
    user: CurrentUser,
    cache: Annotated[FeedCache, Depends(get_feed_cache)],
    topic_ids: Annotated[list[int], Form()] = [],  # noqa: B006 (FastAPI copies defaults)
    family_mode: Annotated[bool, Form()] = False,
    opml_file: Annotated[UploadFile | None, File()] = None,
) -> OnboardingState:
    """Save onboarding choices. Re-posting replaces the chosen topics (used by Settings).

    Multipart form: repeated `topic_ids`, `family_mode`, optional `opml_file`. All fields may be
    empty, which is how the client skips onboarding.
    """
    selected = set(topic_ids)
    if selected:
        known = set(db.scalars(select(Topic.id).where(Topic.id.in_(selected))))
        if unknown := sorted(selected - known):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Unknown topic ids: {unknown}")

    subscription_import = None
    weights = dict.fromkeys(selected, SELECTED_TOPIC_WEIGHT)
    if opml_file is not None and opml_file.filename:
        feed_urls = _read_opml(opml_file)
        show_ids, unmatched = _match_shows(db, feed_urls)
        if show_ids:
            db.execute(
                insert(UserSubscription)
                .values([{"user_id": user.id, "show_id": s} for s in show_ids])
                .on_conflict_do_nothing()
            )
        subscription_import = SubscriptionImport(
            feeds_in_file=len(feed_urls),
            matched_shows=len(show_ids),
            unmatched_feed_urls=unmatched[:50],
        )

    # Topics of every show the listener subscribes to (this import and earlier ones), so
    # re-posting from Settings without a file keeps the interests from subscriptions.
    show_topic_ids = db.scalars(
        select(ShowTopic.topic_id)
        .join(UserSubscription, UserSubscription.show_id == ShowTopic.show_id)
        .where(UserSubscription.user_id == user.id)
        .distinct()
    )
    for topic_id in show_topic_ids:
        weights.setdefault(topic_id, SUBSCRIPTION_TOPIC_WEIGHT)

    db.execute(
        delete(UserInterest).where(
            UserInterest.user_id == user.id, UserInterest.source == InterestSource.ONBOARDING
        )
    )
    if weights:
        stmt = insert(UserInterest).values(
            [
                {
                    "user_id": user.id,
                    "topic_id": topic_id,
                    "weight": weight,
                    "source": InterestSource.ONBOARDING,
                }
                for topic_id, weight in weights.items()
            ]
        )
        # A topic already learned implicitly becomes an explicit (onboarding) interest.
        db.execute(
            stmt.on_conflict_do_update(
                index_elements=["user_id", "topic_id"],
                set_={
                    "weight": func.greatest(UserInterest.weight, stmt.excluded.weight),
                    "source": stmt.excluded.source,
                },
            )
        )

    user.family_mode = family_mode
    user.onboarding_completed = True
    db.commit()
    invalidate_user_feeds(db, cache, user.id)

    state = _state(db, user)
    state.subscription_import = subscription_import
    return state
