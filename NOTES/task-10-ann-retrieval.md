# Task 10: Segment embedding indexing in pgvector for ANN retrieval

**Status:** done · **Depends on:** 9

## What was built

| Where | What |
| --- | --- |
| Migration `2f922b0ebfa8` | Replaces the all-segments HNSW index from task 2 with `ix_segments_embedding_servable_hnsw`: HNSW cosine, `m=16, ef_construction=128`, partial `WHERE review_status = 'approved' AND audio_url IS NOT NULL` |
| `podtok_ranking/retrieval.py` | `nearest_segments(session, vector, k, family_mode, exclude_ids, pools)` → `Neighbor(segment_id, distance)`, nearest first. Also `explain_nearest` and `reindex(engine)`. |
| `podtok_ranking/bench.py`, `cli.py` | `podtok-ranking ann-bench` (`make ann-bench`) and `podtok-ranking reindex` (`make reindex`) |

**`nearest_segments`:**

- **Filters:** servable (the index predicate, repeated so the planner can use the index);
  never needs-visuals; with family mode, not explicit; minus `exclude_ids` (already heard,
  not-for-me); within `pools`.
- **Settings for one query** (`SET LOCAL`): `hnsw.ef_search = max(200, 2k)` and
  `hnsw.iterative_scan = relaxed_order`. The scan runs in a `MATERIALIZED` CTE, re-sorted
  by distance (relaxed order can be slightly out of order).
- **Backfilling embeddings:** not needed. Enrichment (task 6) writes every segment's
  embedding before review, and approval requires finished enrichment (task 7). A model
  change would mean re-running enrichment's embedding step; there's nothing to backfill
  now.

## A bug in the spec's query, and the fix

The spec's query, `… WHERE review_status = 'approved' AND pool IN (…) ORDER BY distance
LIMIT 50`, run over the old all-segments index, fails in two ways:

1. **An HNSW scan returns at most `hnsw.ef_search` rows, 40 by default,** before filters
   apply. `LIMIT 50` could never return 50.
2. **Filtering happens after the scan.** Every pending, rejected or unpublished segment
   among the nearest candidates takes a slot, so a listener near an unreviewed cluster gets
   few or no results.

**The fix has three parts:**

- **The partial index** keeps unservable segments out of the graph entirely.
- **`ef_search` ≥ 2k** removes the cap below the limit.
- **pgvector 0.8's iterative scan** covers per-listener filters (family mode,
  needs-visuals, exclusions), which can't be in the index predicate.

`test_full_limit_despite_many_filtered_neighbours` puts 300 unservable and 300 explicit
segments right at the query point, with 80 eligible ones far away. It gets all 50
results, and the plan is the HNSW index.

## Verification

- **8 new tests** (358 Python tests pass in total). One task-2 test was updated for the new
  index name and its predicate.
  - order and cosine distance (checked against numpy);
  - only servable segments;
  - family mode, exclusions, pools;
  - the full limit despite filtered neighbours;
  - the plan uses the partial index;
  - a 1,000-segment benchmark (recall > 0.9, p95 < 50 ms, no short results);
  - `reindex` runs.
- **Benchmarks** on the dev database (local Docker Postgres 16 with pgvector 0.8.7; each
  run rolled back), with k = 50 and 100 queries near the data:

  | Data | Segments | p50 | p95 | Recall@50 | Bulk build | Inserts with a live index |
  | --- | --- | --- | --- | --- | --- | --- |
  | Clustered (64 clusters) | 1,000 | 3.1 ms | 4.3 ms | 1.000 | 0.2 s | 1.4 s |
  | Clustered (64 clusters) | 10,000 | 3.0 ms | 5.1 ms | 1.000 | 2.1 s | 19.0 s |
  | Uniform random (worst case), ef_search 100 | 10,000 | 5.1 ms | 7.0 ms | 0.430 | 5.9 s | 15.3 s |

  The task's targets are p95 < 50 ms and recall > 0.9 at k=50; both are met on clustered
  data with a wide margin.

- **Tuning on harder data** (10k vectors in 256 noisy clusters, 60 queries):

  | Index | ef_search 100 | ef_search 200 |
  | --- | --- | --- |
  | m16 / efc64, rows inserted one by one (live) | 0.888 | 0.907 |
  | m16 / efc64, built in bulk | 0.968 | 0.987 |
  | **m16 / efc128, built in bulk (chosen)** | 0.975 | **0.989**, p95 7.6 ms |
  | m24 / efc128, built in bulk | 0.988 | 0.997 |
  | m32 / efc200, built in bulk | 0.995 | 1.000 |

- **Uniform random vectors are the worst case.** In 384 dimensions random points are all
  about equally far apart, so "nearest" barely means anything and every ANN index
  struggles. At `ef_search` 800 the planner switches to an exact sequential scan (about
  15–23 ms at 10k rows), which is why recall there is exactly 1.0. Real MiniLM embeddings
  of topical speech are clustered and behave like the clustered rows.
- **Not done:** benchmarking with real segment embeddings. Only synthetic vectors have been
  used, because no real episodes have been processed yet. Re-run `make ann-bench`'s checks
  on real data after task 11.

## Decisions

- **A partial index instead of the full one.** Pending and rejected segments are never
  retrieved, so they only cost index writes and hurt recall. Pool isn't in the predicate:
  both pools are served.
- **The intro isn't part of "servable".** A segment whose intro failed can still play; the
  feed (task 16) decides whether to require `intro_audio_url`.
- **`ef_construction` 128 instead of the spec's 64:** +1–2 points of recall for about 1.7×
  build time (2.5 s per 10k). `m` stays 16; 24 or 32 add a little recall and more memory.
  Revisit at around 100k segments.
- **`ef_search = max(200, 2k)`:** costs about 1 ms over 100 and gains 1–2 points of
  recall. It is set per query with `SET LOCAL`, so nothing else is affected.
- **Reindex after bulk loads.** An HNSW graph built from rows inserted one at a time is
  noticeably worse than one built in bulk (0.89 vs 0.97 recall on the same data).
  `make reindex` (`REINDEX CONCURRENTLY`, which doesn't block) should run after the
  task 11 backfill, and could run nightly.
- **Scale:** at 10k segments even an exact scan is under 25 ms. Postgres HNSW should be
  comfortable to a few million. Moving to a dedicated ANN system (Qdrant or similar) only
  needs to happen behind `nearest_segments`, as the spec plans for phase 3.
