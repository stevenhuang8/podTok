# Task 13: Topics and onboarding

**Status:** done · **Commit:** `aefa506` · **Depends on:** 12

## What was built

| Route | Behaviour |
| --- | --- |
| `GET /topics` | all topics (`id, slug, name, parent_id`), top-level first, by name; public |
| `POST /onboarding` | multipart: repeated `topic_ids`, `family_mode`, optional `opml_file` |
| `GET /onboarding` | current choices: `topic_ids`, `family_mode`, `onboarding_completed`, `subscribed_shows` |

The `POST` response is the onboarding state, plus `subscription_import: {feeds_in_file,
matched_shows, unmatched_feed_urls}` when a file was sent.

## How

- **Migration `cd7b0441bade`:**
  - seeds the 20 top-level topics (Business … Culture) by slug with
    `ON CONFLICT DO NOTHING`;
  - creates two new tables (below).
- **`opml.py`:** parses with `defusedxml` (1 MB cap) and collects the distinct `xmlUrl`s
  (accepting `xmlurl` too). Non-http(s) URLs are skipped. `feed_url_variants()` produces the
  http/https, host-case and trailing-slash spellings so a feed matches `shows.rss_url` either
  way.
- **Onboarding flow:**
  1. Validate the topic ids (400 lists any unknown ones).
  2. Parse the OPML (400 on a bad file, before anything is written).
  3. Subscribe the user to the matched shows.
  4. Delete the user's `source='onboarding'` interests.
  5. Upsert the new ones and set `family_mode` and `onboarding_completed`.
- **Tests (`test_onboarding.py`):**
  - topic listing; save, skip and re-post (implicit interests kept);
  - an implicit topic that gets chosen becomes explicit;
  - unknown topic, auth;
  - OPML matching across URL spellings, idempotent re-import;
  - bad, non-OPML or oversized files (nothing changed);
  - the entity-expansion (billion-laughs) attack is refused.
  - `test_db.py` gained a seeded-topics test and covers the new tables.

## Decisions

- **New tables `show_topics` (show ↔ topic) and `user_subscriptions` (user ↔ show).** The
  spec says to add interests for "matched shows' topics", but shows had no topics. Recording
  subscriptions only as topic interests would also lose the show itself, which task 16's
  "subscribed shows" retrieval source needs. `show_topics` will be filled by the seed catalog
  (task 11) or inferred from segments.
- **Topics are seeded in a migration, not a script**, so every database, including the test
  database, has them. The list is inlined in the migration so it stays frozen.
- **Weights:** a chosen topic is 1.0. A topic that comes only from subscriptions is 0.5.
  When both apply, the chosen 1.0 wins.
- **Re-posting replaces the onboarding interests.** The Settings screen (task 23) reuses
  `POST /onboarding`. Implicit interests are left alone. Subscriptions are only ever added,
  never removed, by a re-post.
- **A chosen topic that was already implicit becomes `source='onboarding'`** with
  `weight = greatest(old, new)`. This is needed because the primary key is
  `(user_id, topic_id)`.
- **Skipping is allowed server-side:** an empty POST just marks onboarding complete. The "3+
  topics" rule is a client-side requirement, because the PRD makes onboarding skippable.
- **Multipart rather than JSON**, because of the file upload. The route is a plain sync
  function and reads the upload synchronously, so the blocking DB work doesn't run on the
  event loop.
- **`GET /topics` is public;** `GET /onboarding` was added beyond the spec for Settings.
- **Known limitation:** `GET /onboarding` reports chosen topics as onboarding interests with
  weight ≥ 1.0. If an implicit weight above 1.0 were ever merged with a subscription-derived
  topic, that topic would show as chosen.
- An existing DB test that inserted a topic with slug `science` was renamed, because the slug
  now collides with seed data.
