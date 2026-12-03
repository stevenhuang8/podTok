# Task 18: Keep-going and library endpoints

**Status:** done · **Commit:** `f7d533f` · **Depends on:** 12

## What was built

| Route | Behaviour |
| --- | --- |
| `GET /episodes/{id}/continue?from_ms=` | episode + show info, `audio_url`, `duration_ms`, `start_ms` |
| `GET /library` | the user's saved episodes, newest first, with show info and `position_ms` |
| `POST /library` | `{episode_id, position_ms?}` → 201 with the item (upsert) |
| `PATCH /library/{episode_id}` | `{position_ms}`; 404 if the episode isn't in the library |
| `DELETE /library/{episode_id}` | 204 |

Each item has: `episode_id, title, show_id, show_title, artwork_url, audio_url,
duration_ms`, plus `start_ms` (continue) or `position_ms, saved_at` (library).

## How

- `routers/library.py` uses joined `LibraryItem` / `Episode` / `Show` queries. No schema
  change was needed.
- **Tests (`test_library.py`):** continue payload, clamping, defaults and 422 for a negative
  `from_ms`; 404 and auth; the full library lifecycle; re-save position rules; newest-first
  ordering; isolation between users; unknown episode; position clamping.

## Decisions

- **Re-saving without `position_ms` keeps the stored position**
  (`ON CONFLICT DO NOTHING`). With `position_ms`, the stored position is updated. Tapping
  "save" again doesn't reset a half-listened episode.
- **Positions are clamped to the episode duration** when it's known, for both continue and
  library.
- **DELETE is idempotent:** it returns 204 even when the item isn't there, so clients can
  retry safely.
- **Ordering is `saved_at DESC`, then `episode_id`**, so the order is stable when two items
  share a timestamp.
- **Keep-going returns the publisher's original `audio_url`** (the full episode), not
  segment audio, so it isn't held back by the segmentation rights flag.
- Uses SQLAlchemy 2.1 row unpacking directly, because `Row.tuple()` / `.tuples()` are
  deprecated.
