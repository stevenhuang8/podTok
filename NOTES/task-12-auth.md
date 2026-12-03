# Task 12: Authentication (sign-up, sign-in)

**Status:** done · **Commit:** `6441524` · **Depends on:** 2

## What was built

| Route | Behaviour |
| --- | --- |
| `POST /auth/signup` | `{email, password}` → creates an `email` user, returns 201 + token |
| `POST /auth/signin` | `{email, password}` → token; 401 on bad credentials; 429 when rate limited |
| `POST /auth/oauth/apple` | `{id_token}` → verifies the Apple ID token, upserts the user, returns a token |
| `POST /auth/oauth/google` | same, for Google |
| `GET /me` | the current user (first protected route) |

Token response: `{access_token, token_type: "bearer", expires_in, user: {id, email,
auth_provider, onboarding_completed, family_mode}}`.

## How

- **Schema:** added `users.password_hash` (nullable, `String(128)`) with migration
  `7f3400452458`.
- **Settings** (`podtok_core.config`): `jwt_secret`, `jwt_ttl_days=7`, `apple_client_ids`,
  `google_client_ids` (comma-separated). These were added to `.env.example`.
- **`security.py`:** bcrypt hashing; HS256 access tokens with `sub`, `iat`, `exp` and
  `typ="access"`.
- **`oauth.py`:** an `IdTokenVerifier` per provider. It checks the RS256 signature, issuer,
  audience, `exp` and `sub`. Keys come from the provider's JWKS through `PyJWKClient`, cached
  for 1 hour.
- **`rate_limit.py`:** a fixed-window limiter (`INCRBY` + `EXPIRE NX`) in Redis, with an
  in-memory version for tests.
- **`deps.py`:** `get_db` and `get_current_user`. The latter reads the bearer token, decodes
  it, loads the user and sets `request.state.user_id`. It returns 401 with
  `WWW-Authenticate: Bearer`.
- **Tests (`test_auth.py`):** signup/signin happy paths, input validation, duplicate email,
  wrong vs unknown email, rate limit, and expired, forged and garbage tokens. Also covered:
  OAuth create and reuse, wrong audience, issuer or key, expired token, an Apple token sent to
  the Google route, an unconfigured provider, and the Redis limiter (real Redis + fail-open).

## Decisions

- **bcrypt directly, not passlib.** passlib is unmaintained. bcrypt only reads 72 bytes, so
  longer passwords are rejected with a 422 rather than silently truncated. Minimum length is 8.
- **Emails are normalised** (trimmed, lower-cased) and used as `auth_id` for the `email`
  provider. The unique `(auth_provider, auth_id)` index catches races, and a duplicate gets a
  409.
- **Timing-safe sign-in:** an unknown email still runs bcrypt against a dummy hash. Wrong
  password and unknown email return the same 401 body.
- **The rate limit counts every sign-in attempt** (5 per email per 15 min), not just failures,
  as the spec says. Even the correct password gets a 429 inside the window. The limiter
  **fails open** if Redis is down, so a Redis outage doesn't lock everyone out.
- **JWT secret:** a fixed dev secret is used only when `ENV` is `local`/`test`. Anywhere else,
  a missing `JWT_SECRET` raises an error.
- **OAuth:** the ID token is verified on the server against provider JWKS, with no call to
  Google's tokeninfo endpoint. Email is stored only when `email_verified` is true; Apple sends
  it as the string `"true"`, so that's handled. Apple only sends the email on the first
  sign-in, so a later sign-in without an email never clears the stored one.
- **Unconfigured provider → 503.** Apple/Google sign-in is off until the client IDs are set,
  rather than accepting any audience.
- **No account linking:** an Apple user and an email user with the same address are separate
  accounts. Nonce checking for Apple is not done yet. Both are open follow-ups.
- **`GET /me`** was added beyond the spec, as the protected route to test against and for
  the app to restore its state on launch.
