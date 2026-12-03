import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
import redis
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from podtok_api.main import app
from podtok_api.oauth import IdTokenVerifier, get_oauth_verifiers
from podtok_api.rate_limit import InMemoryRateLimiter, RedisRateLimiter
from podtok_api.security import JWT_ALGORITHM, create_access_token, jwt_secret
from podtok_core import get_settings
from podtok_core.db import User

PASSWORD = "correct-horse"


def _email() -> str:
    return f"{uuid.uuid4().hex[:12]}@example.com"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- email sign-up / sign-in ---------------------------------------------------------


def test_signup_creates_user_and_returns_working_token(client, db):
    email = _email()
    resp = client.post("/auth/signup", json={"email": email.upper(), "password": PASSWORD})
    assert resp.status_code == 201
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 7 * 24 * 3600
    assert body["user"]["email"] == email
    assert body["user"]["onboarding_completed"] is False
    assert body["user"]["family_mode"] is False

    user = db.scalars(select(User).where(User.email == email)).one()
    assert user.auth_provider == "email"
    assert user.auth_id == email
    assert user.password_hash and PASSWORD not in user.password_hash

    me = client.get("/me", headers=_bearer(body["access_token"]))
    assert me.status_code == 200
    assert me.json()["id"] == str(user.id)


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "not-an-email", "password": PASSWORD},
        {"email": "a@example.com", "password": "short"},
        {"email": "a@example.com", "password": "x" * 73},
        {"email": "a@example.com"},
    ],
)
def test_signup_rejects_invalid_input(client, payload):
    assert client.post("/auth/signup", json=payload).status_code == 422


def test_signup_duplicate_email_conflicts(client):
    email = _email()
    assert client.post("/auth/signup", json={"email": email, "password": PASSWORD}).is_success
    resp = client.post("/auth/signup", json={"email": email.title(), "password": PASSWORD})
    assert resp.status_code == 409


def test_signin_with_correct_password(client):
    email = _email()
    client.post("/auth/signup", json={"email": email, "password": PASSWORD})
    resp = client.post("/auth/signin", json={"email": f"  {email.upper()} ", "password": PASSWORD})
    assert resp.status_code == 200
    assert client.get("/me", headers=_bearer(resp.json()["access_token"])).status_code == 200


def test_signin_wrong_password_and_unknown_email_look_the_same(client):
    email = _email()
    client.post("/auth/signup", json={"email": email, "password": PASSWORD})
    wrong = client.post("/auth/signin", json={"email": email, "password": "wrong-password"})
    unknown = client.post("/auth/signin", json={"email": _email(), "password": PASSWORD})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_signin_rate_limited_after_five_attempts(client):
    email = _email()
    client.post("/auth/signup", json={"email": email, "password": PASSWORD})
    for _ in range(5):
        resp = client.post("/auth/signin", json={"email": email, "password": "wrong-password"})
        assert resp.status_code == 401
    # Even the correct password is refused until the window passes.
    resp = client.post("/auth/signin", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 429
    assert "Retry-After" in resp.headers
    # Other emails are unaffected.
    other = client.post("/auth/signin", json={"email": _email(), "password": PASSWORD})
    assert other.status_code == 401


def test_in_memory_rate_limiter_window_resets():
    now = [0.0]
    limiter = InMemoryRateLimiter(clock=lambda: now[0])
    assert all(limiter.hit("k", 2, 60) for _ in range(2))
    assert not limiter.hit("k", 2, 60)
    now[0] = 61
    assert limiter.hit("k", 2, 60)


def test_redis_rate_limiter():
    client = redis.Redis.from_url(get_settings().redis_url)
    try:
        client.ping()
    except redis.RedisError:
        pytest.skip("Redis not reachable; run `make up`")
    key = f"test:{uuid.uuid4()}"
    limiter = RedisRateLimiter(client)
    try:
        assert all(limiter.hit(key, 3, 60) for _ in range(3))
        assert not limiter.hit(key, 3, 60)
        assert 0 < client.ttl(f"ratelimit:{key}") <= 60
    finally:
        client.delete(f"ratelimit:{key}")


def test_redis_rate_limiter_fails_open_when_redis_is_down():
    limiter = RedisRateLimiter(redis.Redis(port=1, socket_connect_timeout=0.1))
    assert limiter.hit("k", 1, 60)
    assert limiter.hit("k", 1, 60)


# --- protected routes ----------------------------------------------------------------


def test_protected_route_requires_token(client):
    resp = client.get("/me")
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == "Bearer"


def test_protected_route_rejects_garbage_token(client):
    assert client.get("/me", headers=_bearer("not.a.jwt")).status_code == 401


def test_protected_route_rejects_expired_token(client, auth_headers):
    user_id = client.get("/me", headers=auth_headers).json()["id"]
    token, _ = create_access_token(uuid.UUID(user_id), now=datetime.now(UTC) - timedelta(days=8))
    assert client.get("/me", headers=_bearer(token)).status_code == 401


def test_protected_route_rejects_token_signed_with_other_secret(client, auth_headers):
    user_id = client.get("/me", headers=auth_headers).json()["id"]
    now = datetime.now(UTC)
    forged = jwt.encode(
        {"sub": user_id, "typ": "access", "iat": now, "exp": now + timedelta(days=1)},
        "some-other-secret-that-is-long-enough-for-hs256",
        algorithm=JWT_ALGORITHM,
    )
    assert client.get("/me", headers=_bearer(forged)).status_code == 401


def test_protected_route_rejects_token_for_deleted_user(client):
    token, _ = create_access_token(uuid.uuid4())
    assert client.get("/me", headers=_bearer(token)).status_code == 401


def test_access_token_claims():
    user_id = uuid.uuid4()
    token, _ = create_access_token(user_id)
    claims = jwt.decode(token, jwt_secret(), algorithms=[JWT_ALGORITHM])
    assert claims["sub"] == str(user_id)
    assert claims["exp"] - claims["iat"] == 7 * 24 * 3600


# --- OAuth ---------------------------------------------------------------------------


@pytest.mark.parametrize("provider", ["apple", "google"])
def test_oauth_signin_creates_then_reuses_user(client, db, make_id_token, provider):
    sub = f"{provider}-{uuid.uuid4()}"
    email = _email()
    first = client.post(
        f"/auth/oauth/{provider}",
        json={"id_token": make_id_token(provider, sub=sub, email=email, email_verified=True)},
    )
    assert first.status_code == 200, first.text
    assert first.json()["user"]["auth_provider"] == provider
    assert first.json()["user"]["email"] == email

    # Apple omits the email after the first sign-in; the stored one must survive.
    second = client.post(
        f"/auth/oauth/{provider}", json={"id_token": make_id_token(provider, sub=sub)}
    )
    assert second.status_code == 200
    assert second.json()["user"]["id"] == first.json()["user"]["id"]
    assert second.json()["user"]["email"] == email

    users = db.scalars(select(User).where(User.auth_provider == provider, User.auth_id == sub))
    assert len(users.all()) == 1


def test_apple_string_email_verified_is_accepted(client, make_id_token):
    email = _email()
    resp = client.post(
        "/auth/oauth/apple",
        json={"id_token": make_id_token("apple", email=email, email_verified="true")},
    )
    assert resp.json()["user"]["email"] == email


def test_oauth_unverified_email_not_stored(client, make_id_token):
    resp = client.post(
        "/auth/oauth/google",
        json={"id_token": make_id_token("google", email=_email(), email_verified=False)},
    )
    assert resp.status_code == 200
    assert resp.json()["user"]["email"] is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "someone-elses-client-id"},
        {"iss": "https://evil.example.com"},
        {"exp": 1_000_000_000, "iat": 999_999_000},
        {"sub": None},
    ],
    ids=["wrong-audience", "wrong-issuer", "expired", "no-subject"],
)
def test_oauth_rejects_bad_tokens(client, make_id_token, overrides):
    resp = client.post(
        "/auth/oauth/google", json={"id_token": make_id_token("google", **overrides)}
    )
    assert resp.status_code == 401


def test_oauth_rejects_token_signed_by_other_key(client):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = jwt.encode(
        {"iss": "https://accounts.google.com", "aud": "x", "sub": "s", "iat": 0, "exp": 2**31},
        other,
        algorithm="RS256",
    )
    assert client.post("/auth/oauth/google", json={"id_token": token}).status_code == 401


def test_oauth_apple_token_not_accepted_on_google_route(client, make_id_token):
    resp = client.post("/auth/oauth/google", json={"id_token": make_id_token("apple")})
    assert resp.status_code == 401


def test_unconfigured_provider_returns_503(client):
    unconfigured = IdTokenVerifier("google", ("x",), [], lambda _: None)
    app.dependency_overrides[get_oauth_verifiers] = lambda: {"google": unconfigured}
    resp = client.post("/auth/oauth/google", json={"id_token": "anything"})
    assert resp.status_code == 503
