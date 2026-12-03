"""Keep going (play the full episode after a segment) and the saved-episodes library."""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from podtok_api.deps import CurrentUser, DbSession
from podtok_core.db import Episode, LibraryItem, Show

router = APIRouter(tags=["library"])


class EpisodeOut(BaseModel):
    episode_id: uuid.UUID
    title: str
    show_id: uuid.UUID
    show_title: str
    artwork_url: str | None
    audio_url: str
    duration_ms: int | None


class ContinueOut(EpisodeOut):
    start_ms: int


class LibraryItemOut(EpisodeOut):
    position_ms: int
    saved_at: datetime


class LibraryAdd(BaseModel):
    episode_id: uuid.UUID
    position_ms: int | None = Field(default=None, ge=0)


class LibraryPositionUpdate(BaseModel):
    position_ms: int = Field(ge=0)


def _episode_out(episode: Episode, show: Show) -> dict:
    return {
        "episode_id": episode.id,
        "title": episode.title,
        "show_id": show.id,
        "show_title": show.title,
        "artwork_url": show.artwork_url,
        "audio_url": episode.audio_url,
        "duration_ms": episode.duration_ms,
    }


def _get_episode(db: Session, episode_id: uuid.UUID) -> tuple[Episode, Show]:
    row = db.execute(
        select(Episode, Show).join(Show, Episode.show_id == Show.id).where(Episode.id == episode_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Episode not found")
    episode, show = row
    return episode, show


def _clamp(position_ms: int, duration_ms: int | None) -> int:
    return min(position_ms, duration_ms) if duration_ms else position_ms


@router.get("/episodes/{episode_id}/continue")
def continue_episode(
    episode_id: uuid.UUID,
    db: DbSession,
    user: CurrentUser,
    from_ms: int = Query(default=0, ge=0),
) -> ContinueOut:
    """Everything the player needs to keep going past the segment into the full episode."""
    episode, show = _get_episode(db, episode_id)
    return ContinueOut(**_episode_out(episode, show), start_ms=_clamp(from_ms, episode.duration_ms))


def _library_item(db: Session, user_id: uuid.UUID, episode_id: uuid.UUID) -> LibraryItemOut | None:
    row = db.execute(
        select(LibraryItem, Episode, Show)
        .join(Episode, LibraryItem.episode_id == Episode.id)
        .join(Show, Episode.show_id == Show.id)
        .where(LibraryItem.user_id == user_id, LibraryItem.episode_id == episode_id)
    ).one_or_none()
    if row is None:
        return None
    item, episode, show = row
    return LibraryItemOut(
        **_episode_out(episode, show), position_ms=item.position_ms, saved_at=item.saved_at
    )


@router.get("/library")
def list_library(db: DbSession, user: CurrentUser) -> list[LibraryItemOut]:
    rows = db.execute(
        select(LibraryItem, Episode, Show)
        .join(Episode, LibraryItem.episode_id == Episode.id)
        .join(Show, Episode.show_id == Show.id)
        .where(LibraryItem.user_id == user.id)
        .order_by(LibraryItem.saved_at.desc(), LibraryItem.episode_id)
    )
    return [
        LibraryItemOut(
            **_episode_out(episode, show), position_ms=item.position_ms, saved_at=item.saved_at
        )
        for item, episode, show in rows
    ]


@router.post("/library", status_code=status.HTTP_201_CREATED)
def save_to_library(body: LibraryAdd, db: DbSession, user: CurrentUser) -> LibraryItemOut:
    """Save an episode. Saving again updates the position if one is given."""
    episode, _ = _get_episode(db, body.episode_id)
    position = _clamp(body.position_ms or 0, episode.duration_ms)
    stmt = insert(LibraryItem).values(user_id=user.id, episode_id=episode.id, position_ms=position)
    if body.position_ms is None:
        stmt = stmt.on_conflict_do_nothing()
    else:
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_id", "episode_id"], set_={"position_ms": position}
        )
    db.execute(stmt)
    db.commit()
    item = _library_item(db, user.id, episode.id)
    assert item is not None
    return item


@router.patch("/library/{episode_id}")
def update_library_position(
    episode_id: uuid.UUID, body: LibraryPositionUpdate, db: DbSession, user: CurrentUser
) -> LibraryItemOut:
    item = db.get(LibraryItem, (user.id, episode_id))
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Episode is not in your library")
    episode = db.get(Episode, episode_id)
    item.position_ms = _clamp(body.position_ms, episode.duration_ms if episode else None)
    db.commit()
    out = _library_item(db, user.id, episode_id)
    assert out is not None
    return out


@router.delete("/library/{episode_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_from_library(episode_id: uuid.UUID, db: DbSession, user: CurrentUser) -> Response:
    """Idempotent: removing an episode that is not saved also returns 204."""
    db.execute(
        delete(LibraryItem).where(
            LibraryItem.user_id == user.id, LibraryItem.episode_id == episode_id
        )
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
