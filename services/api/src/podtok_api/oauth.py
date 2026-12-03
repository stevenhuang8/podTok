"""Verification of Sign in with Apple / Google ID tokens against the providers' public keys."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import jwt

from podtok_core import get_settings

APPLE_ISSUERS = ("https://appleid.apple.com",)
APPLE_JWKS_URL = "https://appleid.apple.com/auth/keys"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"


class OAuthTokenError(Exception):
    pass


class ProviderNotConfiguredError(Exception):
    pass


@dataclass(frozen=True)
class OAuthIdentity:
    subject: str
    email: str | None


# Given a raw ID token, return the public key that signed it.
KeyResolver = Callable[[str], Any]


def _jwks_resolver(url: str) -> KeyResolver:
    client = jwt.PyJWKClient(url, cache_keys=True, lifespan=3600)
    return lambda token: client.get_signing_key_from_jwt(token).key


def _is_true(value: Any) -> bool:
    # Apple sends booleans as the strings "true"/"false".
    return value is True or value == "true"


class IdTokenVerifier:
    def __init__(
        self,
        provider: str,
        issuers: tuple[str, ...],
        audiences: list[str],
        key_resolver: KeyResolver,
    ):
        self.provider = provider
        self.issuers = issuers
        self.audiences = audiences
        self.key_resolver = key_resolver

    def verify(self, id_token: str) -> OAuthIdentity:
        if not self.audiences:
            raise ProviderNotConfiguredError(f"{self.provider} sign-in is not configured")
        try:
            key = self.key_resolver(id_token)
            claims = jwt.decode(
                id_token,
                key,
                algorithms=["RS256"],
                audience=self.audiences,
                issuer=list(self.issuers),
                options={"require": ["sub", "iss", "aud", "exp", "iat"]},
            )
        except (jwt.PyJWTError, ValueError) as exc:
            raise OAuthTokenError(str(exc)) from exc
        email = claims.get("email")
        if not _is_true(claims.get("email_verified")):
            email = None
        return OAuthIdentity(subject=str(claims["sub"]), email=email.lower() if email else None)


def _split(ids: str) -> list[str]:
    return [i.strip() for i in ids.split(",") if i.strip()]


@lru_cache
def get_oauth_verifiers() -> dict[str, IdTokenVerifier]:
    settings = get_settings()
    return {
        "apple": IdTokenVerifier(
            "apple",
            APPLE_ISSUERS,
            _split(settings.apple_client_ids),
            _jwks_resolver(APPLE_JWKS_URL),
        ),
        "google": IdTokenVerifier(
            "google",
            GOOGLE_ISSUERS,
            _split(settings.google_client_ids),
            _jwks_resolver(GOOGLE_JWKS_URL),
        ),
    }
