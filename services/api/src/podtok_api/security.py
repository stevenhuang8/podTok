"""Password hashing and the API's own access tokens (HS256 JWTs)."""

import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import bcrypt
import jwt

from podtok_core import get_settings

JWT_ALGORITHM = "HS256"
# bcrypt only reads the first 72 bytes; longer passwords are rejected at the API edge.
BCRYPT_MAX_BYTES = 72
_LOCAL_DEV_SECRET = "podtok-local-dev-secret-do-not-use-in-production"

# Hash compared against when the user does not exist, so a sign-in for an unknown email
# takes as long as one with a wrong password.
_DUMMY_HASH = bcrypt.hashpw(b"podtok-dummy-password", bcrypt.gensalt()).decode()


class InvalidTokenError(Exception):
    pass


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str | None) -> bool:
    candidate = password.encode()[:BCRYPT_MAX_BYTES]
    if password_hash is None:
        bcrypt.checkpw(candidate, _DUMMY_HASH.encode())
        return False
    return bcrypt.checkpw(candidate, password_hash.encode())


@lru_cache
def jwt_secret() -> str:
    settings = get_settings()
    if settings.jwt_secret:
        return settings.jwt_secret
    if settings.env == "local" or settings.env == "test":
        return _LOCAL_DEV_SECRET
    raise RuntimeError("JWT_SECRET must be set when ENV is not local")


def create_access_token(user_id: uuid.UUID, *, now: datetime | None = None) -> tuple[str, int]:
    """Return (token, expires_in_seconds)."""
    now = now or datetime.now(UTC)
    ttl = timedelta(days=get_settings().jwt_ttl_days)
    claims = {"sub": str(user_id), "iat": now, "exp": now + ttl, "typ": "access"}
    return jwt.encode(claims, jwt_secret(), algorithm=JWT_ALGORITHM), int(ttl.total_seconds())


def decode_access_token(token: str) -> uuid.UUID:
    try:
        claims = jwt.decode(
            token, jwt_secret(), algorithms=[JWT_ALGORITHM], options={"require": ["sub", "exp"]}
        )
        if claims.get("typ") != "access":
            raise InvalidTokenError("wrong token type")
        return uuid.UUID(claims["sub"])
    except (jwt.PyJWTError, ValueError) as exc:
        raise InvalidTokenError(str(exc)) from exc
