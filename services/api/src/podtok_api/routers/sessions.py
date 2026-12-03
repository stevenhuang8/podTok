"""Drive sessions: one per drive, from start to end, with an optional spoken topic intent."""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, status
from pydantic import AwareDatetime, BaseModel, Field

from podtok_api.deps import CurrentUser, DbSession
from podtok_core.db import DriveSession, User

router = APIRouter(prefix="/sessions", tags=["sessions"])


class SessionCreate(BaseModel):
    expected_duration_ms: int | None = Field(default=None, gt=0)
    route_type: str | None = Field(default=None, max_length=32)  # commute, trip, delivery, ...


class SessionUpdate(BaseModel):
    ended_at: AwareDatetime | None = None
    # Set by "Play something about <topic>"; send null to clear it.
    session_intent_topic: str | None = Field(default=None, max_length=64)


class SessionOut(BaseModel):
    id: uuid.UUID
    started_at: datetime
    ended_at: datetime | None
    expected_duration_ms: int | None
    route_type: str | None
    session_intent_topic: str | None

    model_config = {"from_attributes": True}


def get_owned_session(db: DbSession, user: User, session_id: uuid.UUID) -> DriveSession:
    """Load a session, 404 if missing and 403 if it belongs to someone else."""
    session = db.get(DriveSession, session_id)
    if session is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
    if session.user_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your session")
    return session


@router.post("", status_code=status.HTTP_201_CREATED)
def start_session(body: SessionCreate, db: DbSession, user: CurrentUser) -> SessionOut:
    session = DriveSession(user_id=user.id, **body.model_dump())
    db.add(session)
    db.commit()
    db.refresh(session)
    return SessionOut.model_validate(session)


@router.get("/{session_id}")
def get_session(session_id: uuid.UUID, db: DbSession, user: CurrentUser) -> SessionOut:
    return SessionOut.model_validate(get_owned_session(db, user, session_id))


@router.patch("/{session_id}")
def update_session(
    session_id: uuid.UUID, body: SessionUpdate, db: DbSession, user: CurrentUser
) -> SessionOut:
    session = get_owned_session(db, user, session_id)
    changes = body.model_dump(exclude_unset=True)
    if "ended_at" in changes:
        ended_at = changes["ended_at"]
        if ended_at is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "ended_at cannot be null")
        if ended_at < session.started_at:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "ended_at is before the session started"
            )
        session.ended_at = ended_at
    if "session_intent_topic" in changes:
        topic = (changes["session_intent_topic"] or "").strip()
        session.session_intent_topic = topic or None
    db.commit()
    return SessionOut.model_validate(session)
