# Task 16: Simple retrieval and heuristic ranker for the feed

**Status:** done · **Depends on:** 10, 13, 15 · **Used by:** task 17 (`GET /feed`)

## What was built

| Where | What |
| --- | --- |
| `podtok_ranking/feed.py` | `FeedRanker().generate(session, user_id, session_id=, exclude=, limit=10)` → `FeedResult(items, listener, candidates, timings_ms)` |
| `podtok_ranking/retrieval.py` | `nearest_segments(..., require_intro=True)` also filters out segments without a spoken intro |

Each `FeedItem` has: `id, episode_id, show_id, show_title, artwork_url, title, topics,
duration_ms, audio_url, intro_audio_url, embedding` (384 floats, for task 22), `score`,
`sources` (which retrieval sources found it) and `slot` (`ranked` or `exploration`).
The caller commits, because generating a feed may refresh `listener_embeddings`.

**Task 17 should** create one `FeedRanker` per process (it caches topic embeddings for 10
minutes), check that the user owns the session, and commit after `generate`.

## How it works

1. **Listener embedding:**
   - **From history:** the mean of completed segments' embeddings (the last 200 `complete`
     events), weighted by `seconds_played`, or by the duration if that is missing.
   - **From interests:** the mean of the listener's topic embeddings, weighted by interest
     weight. A topic's embedding is the mean of its servable segments' embeddings.
   - **Both:** blended. History's share is n / (n + 5) for n completions.
   - **Neither** (onboarding skipped, nothing heard): there is no ANN source.
   - **Storage:** the result goes in `listener_embeddings`, and a row under 5 minutes old is
     reused (`listener = "cached"`).
2. **Retrieval** (up to 200 candidates):
   - **ANN:** 100 by cosine (the task 10 index).
   - **Popular:** 50 by `listen_count` from `pool='main'`, or from `test` while main is empty.
   - **Subscriptions:** 30 newest from `user_subscriptions` shows.
   - **Exploration:** a random 20 from `pool='test'` or with `listen_count` < 1000.
   - **Applies to every source:** approved, `audio_url` **and** `intro_audio_url` set, not
     `needs_visuals`, not explicit in family mode, and not excluded.
3. **Excluded:**
   - the `exclude` ids (what the client already holds);
   - every segment the listener completed or marked "not for me";
   - every segment with any event in this session (shown, skipped, played).
4. **Score** = topic_match + skip + not_for_me + fresh + popularity. The parts are kept on
   each candidate for debugging.
5. **Rerank:** greedy by score.
   - No two consecutive segments from one show.
   - At most 2 per primary topic (`topics[0]`) in the top 10.
   - Slots 3, 9, 15… take the best exploration candidate.
   - **When the rules can't be met:** the topic rule is dropped first, then the show rule,
     so the feed is only short when candidates run out. An exploration slot never breaks
     the show rule; with no suitable explorer it is filled as a ranked slot.

## Departures from the spec, and why

- **Subscriptions come from `user_subscriptions`** (task 13), not `user_interests`, which
  holds topics, not shows.
- **`user_interest.embedding` doesn't exist,** so topic embeddings are computed as above.
- **Without interests, topic_match is cosine(segment, listener).** The spec's formula would
  give 0 for every candidate of a listener who skipped onboarding but has a history.
- **Popularity is capped at 0.5** (`0.5 * min(listen_count / 1000, 1)`). Uncapped, a
  segment with 25,000 listens would outweigh the −10 not-for-me penalty.
- **Not-for-me, as implemented:**
  - the segment itself is excluded;
  - −10 for the same show;
  - −10 for any segment within cosine 0.85 of a marked segment ("similar", per the test
    strategy).
  - **Not "same topic":** one "not for me" on a science clip would otherwise bury all of
    science. Revisit if listeners expect topic-wide effects.
- **Freshness** is read as "the episode came out in the last 7 days".
- **The spec doesn't say to exclude segments already completed, marked, or met this
  session.** Without that, a refetch keeps offering what the listener just skipped or
  finished.
- **Intro required:** the feed only serves segments with `intro_audio_url`. This settles
  the open item from task 10. It matches `seed status`'s "servable", and the client always
  plays the intro.
- **Not per the spec, by design:** subscriptions get no score bonus, so subscribed shows'
  segments are retrieved but compete on the same score. If they should be favoured, add a
  term.

## Verification

- **31 ranking tests pass (23 new); full suite green.**
  - **Unit tests:** score parts, the popularity cap, the listener fallback, penalties; the
    rerank show rule (and its relaxation), the topic rule, exploration slots 3 and 9, an
    explorer that would repeat a show; the topic-cache TTL.
  - **Tests on a synthetic catalog** (6 topics × 5 shows × 4 segments, an embedding
    direction per topic):
    - cold start (popular + exploration only);
    - three interests (each gets exactly 2 of the top 10; ANN, popular and exploration are
      all present; 2 exploration slots);
    - no back-to-back shows across 20-item feeds;
    - topic diversity;
    - a session skip moves the skipped topic down, and only within that session;
    - not-for-me (segment, show and similar segments gone);
    - family mode; unservable and needs-visuals never served;
    - exclude and finished segments;
    - the listener cache, then the blend;
    - history alone drives ANN;
    - the subscriptions source; popular prefers main.
  - **Latency:** a test checks p95 < 300 ms on the test catalog.
- **Benchmark** (synthetic catalog in the dev database, rolled back; 3 interests, 30
  events; 50 feeds each):

  | Segments | Listener recomputed p50 / p95 | Cached p50 / p95 |
  | --- | --- | --- |
  | 5,000 | 40 / 44 ms | 38 / 40 ms |
  | 20,000 | 50 / 70 ms | 50 / 60 ms |

  The first 20k run took a p95 of 135 ms. Loading candidates in one join planned badly on
  tables without statistics (a nested loop over all episodes). Candidates are now loaded
  with two primary-key lookups, which doesn't depend on statistics. ANN plus the other
  sources take about 20 ms at 20k; the random exploration query (`ORDER BY random()`) is
  the part that grows with the catalog. Replace it with `TABLESAMPLE` if the catalog
  reaches hundreds of thousands of segments.
- **Not yet done:** a run on real embeddings (that needs the task 11 backfill).
