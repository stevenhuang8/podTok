import time
import uuid
from collections.abc import Iterator

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from podtok_api.deps import get_db
from podtok_api.event_stream import InMemoryEventPublisher, get_event_publisher
from podtok_api.feed_cache import InMemoryFeedCache, get_feed_cache
from podtok_api.main import app
from podtok_api.oauth import APPLE_ISSUERS, GOOGLE_ISSUERS, IdTokenVerifier, get_oauth_verifiers
from podtok_api.rate_limit import InMemoryRateLimiter, get_rate_limiter
from podtok_api.routers.feed import get_feed_ranker
from podtok_ranking.feed import FeedRanker

APPLE_CLIENT_ID = "com.example.podtok"
GOOGLE_CLIENT_ID = "podtok-test.apps.googleusercontent.com"


@pytest.fixture(scope="session")
def oauth_private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def make_id_token(oauth_private_key):
    """Sign an ID token like Apple or Google would, with the test key."""

    def _make(provider: str = "google", **overrides) -> str:
        now = int(time.time())
        claims = {
            "iss": APPLE_ISSUERS[0] if provider == "apple" else GOOGLE_ISSUERS[0],
            "aud": APPLE_CLIENT_ID if provider == "apple" else GOOGLE_CLIENT_ID,
            "sub": f"{provider}-{uuid.uuid4()}",
            "iat": now,
            "exp": now + 600,
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, oauth_private_key, algorithm="RS256")

    return _make


@pytest.fixture
def rate_limiter() -> InMemoryRateLimiter:
    return InMemoryRateLimiter()


@pytest.fixture
def event_publisher() -> InMemoryEventPublisher:
    return InMemoryEventPublisher()


@pytest.fixture
def feed_cache() -> InMemoryFeedCache:
    return InMemoryFeedCache()


@pytest.fixture
def client(
    db, oauth_private_key, rate_limiter, event_publisher, feed_cache
) -> Iterator[TestClient]:
    """API client whose requests share the rolled-back test DB session."""
    public_key = oauth_private_key.public_key()
    verifiers = {
        "apple": IdTokenVerifier("apple", APPLE_ISSUERS, [APPLE_CLIENT_ID], lambda _: public_key),
        "google": IdTokenVerifier(
            "google", GOOGLE_ISSUERS, [GOOGLE_CLIENT_ID], lambda _: public_key
        ),
    }
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
    app.dependency_overrides[get_oauth_verifiers] = lambda: verifiers
    app.dependency_overrides[get_event_publisher] = lambda: event_publisher
    app.dependency_overrides[get_feed_cache] = lambda: feed_cache
    # A fresh ranker per test: its topic-embedding cache must not outlive the rolled-back DB.
    ranker = FeedRanker()
    app.dependency_overrides[get_feed_ranker] = lambda: ranker
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _signup(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/auth/signup", json={"email": f"{uuid.uuid4().hex}@example.com", "password": "hunter22!"}
    )
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
def auth_headers(client) -> dict[str, str]:
    """Headers for a freshly signed-up email user."""
    return _signup(client)


@pytest.fixture
def other_auth_headers(client) -> dict[str, str]:
    """Headers for a second, unrelated user."""
    return _signup(client)
