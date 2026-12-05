"""Sign-up and sign-in: email/password, Sign in with Apple, Sign in with Google."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from podtok_api.deps import CurrentUser, DbSession
from podtok_api.feed_cache import FeedCache, get_feed_cache, invalidate_user_feeds
from podtok_api.oauth import (
    IdTokenVerifier,
    OAuthTokenError,
    ProviderNotConfiguredError,
    get_oauth_verifiers,
)
from podtok_api.rate_limit import RateLimiter, get_rate_limiter
from podtok_api.security import (
    BCRYPT_MAX_BYTES,
    create_access_token,
    hash_password,
    verify_password,
)
from podtok_core.db import User

router = APIRouter(tags=["auth"])

EMAIL_PROVIDER = "email"
SIGNIN_LIMIT = 5
SIGNIN_WINDOW_S = 15 * 60
MIN_PASSWORD_LENGTH = 8


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=MIN_PASSWORD_LENGTH)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, v: str) -> str:
        return v.strip().lower()

    @field_validator("password")
    @classmethod
    def _password_fits_bcrypt(cls, v: str) -> str:
        if len(v.encode()) > BCRYPT_MAX_BYTES:
            raise ValueError(f"password must be at most {BCRYPT_MAX_BYTES} bytes")
        return v


class OAuthSignIn(BaseModel):
    id_token: str = Field(min_length=1)


class UserOut(BaseModel):
    id: uuid.UUID
    email: str | None
    auth_provider: str
    onboarding_completed: bool
    family_mode: bool

    model_config = {"from_attributes": True}


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


def _token_response(user: User) -> TokenResponse:
    token, expires_in = create_access_token(user.id)
    return TokenResponse(
        access_token=token, expires_in=expires_in, user=UserOut.model_validate(user)
    )


def _find_user(db: Session, provider: str, auth_id: str) -> User | None:
    return db.scalars(
        select(User).where(User.auth_provider == provider, User.auth_id == auth_id)
    ).one_or_none()


@router.post("/auth/signup", status_code=status.HTTP_201_CREATED)
def signup(body: Credentials, db: DbSession) -> TokenResponse:
    if _find_user(db, EMAIL_PROVIDER, body.email):
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    user = User(
        auth_provider=EMAIL_PROVIDER,
        auth_id=body.email,
        email=body.email,
        password_hash=hash_password(body.password),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:  # lost a race with a concurrent sign-up
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An account with this email already exists"
        ) from None
    return _token_response(user)


@router.post("/auth/signin")
def signin(
    body: Credentials,
    db: DbSession,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
) -> TokenResponse:
    if not limiter.hit(f"signin:{body.email}", SIGNIN_LIMIT, SIGNIN_WINDOW_S):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many sign-in attempts; try again later",
            headers={"Retry-After": str(SIGNIN_WINDOW_S)},
        )
    user = _find_user(db, EMAIL_PROVIDER, body.email)
    # Always run bcrypt (against a dummy hash for unknown emails) so timing doesn't reveal
    # which emails have accounts.
    password_ok = verify_password(body.password, user.password_hash if user else None)
    if user is None or not password_ok:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect email or password")
    return _token_response(user)


def _oauth_signin(provider: str, body: OAuthSignIn, db: Session, verifier: IdTokenVerifier):
    try:
        identity = verifier.verify(body.id_token)
    except ProviderNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    except OAuthTokenError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid ID token") from None

    user = _find_user(db, provider, identity.subject)
    if user is None:
        user = User(auth_provider=provider, auth_id=identity.subject, email=identity.email)
        db.add(user)
    elif identity.email:
        # Apple only sends the email on first sign-in; never overwrite it with nothing.
        user.email = identity.email
    try:
        db.commit()
    except IntegrityError:  # concurrent first sign-in created the user
        db.rollback()
        user = _find_user(db, provider, identity.subject)
        if user is None:
            raise
    return _token_response(user)


Verifiers = Annotated[dict[str, IdTokenVerifier], Depends(get_oauth_verifiers)]


@router.post("/auth/oauth/apple")
def oauth_apple(body: OAuthSignIn, db: DbSession, verifiers: Verifiers) -> TokenResponse:
    return _oauth_signin("apple", body, db, verifiers["apple"])


@router.post("/auth/oauth/google")
def oauth_google(body: OAuthSignIn, db: DbSession, verifiers: Verifiers) -> TokenResponse:
    return _oauth_signin("google", body, db, verifiers["google"])


@router.get("/me")
def me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)


class UserUpdate(BaseModel):
    family_mode: bool | None = None

    model_config = {"extra": "forbid"}


@router.patch("/me")
def update_me(
    body: UserUpdate,
    db: DbSession,
    user: CurrentUser,
    cache: Annotated[FeedCache, Depends(get_feed_cache)],
) -> UserOut:
    """Change account settings (Settings screen). Only the fields sent are changed."""
    if body.family_mode is not None and body.family_mode != user.family_mode:
        user.family_mode = body.family_mode
        db.commit()
        # Family mode filters the feed: don't serve a cached feed from before the switch.
        invalidate_user_feeds(db, cache, user.id)
    return UserOut.model_validate(user)
