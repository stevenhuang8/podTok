# Task 22: On-device queue rerank after skips

**Status:** done · **Depends on:** 21

## What was built

When the listener skips a segment (or says "not for me"), queued segments whose embedding
is too similar to it move behind the rest of the queue, so the next one is different. This
happens on the phone immediately; the server only learns of the skip at the next event
upload (up to 30 s later).

| Where | What |
| --- | --- |
| `src/player/rerank.ts` | `cosine`, `maxSimilarity`, `splitSimilar`; `SIMILARITY_THRESHOLD` (0.6), `RECENT_SKIPS` (5) |
| `src/player/PlayerController.ts` | `avoidSimilar` on skip / not-for-me; a separate `demoted` tail; new batches checked against recent skips |
| `__tests__/rerank.test.ts` | 11 tests |

### Behaviour

- **On skip and not-for-me** (button or double skip), every queued segment with cosine
  similarity > 0.6 to the skipped one moves to the **demoted** tail. Both the queue and the
  tail stay in the feed's original rank order.
- **Demoted segments are not dropped.** They play after everything else, and only once a
  refill has had a chance to bring fresh segments. Offline, they still play rather than
  silence.
- **If moving them leaves fewer than 3 in the queue,** a new batch is fetched (and
  prefetched) straight away. If the whole queue was similar, the next segment comes from
  that new batch.
- **New batches are checked against the last 5 skips,** because the server may not have
  seen them yet and can serve more of the same.
- **The skip / not-for-me event records `metadata.reranked`** (how many segments moved),
  so analytics can see how often this fires.
- **Speed:** 200 queued segments × 5 skips of 384 floats takes well under 100 ms in the
  test (it's ~400k multiply-adds).

## Decisions

- **Threshold 0.6, not the 0.8 the task suggests.** Measured with the project's own
  embedder (all-MiniLM-L6-v2 via fastembed, mean of sentence embeddings as in task 6) on
  sample podcast-style passages:
  - same subject (two NBA takes, two AI-product takes): **0.39–0.44**;
  - related (NBA vs NFL): **0.13–0.27**;
  - unrelated: **about 0** (−0.13 to 0.11).

  At 0.8 the rerank would only ever catch near duplicates. Real segments are minutes long,
  and averaging many sentences raises similarities somewhat, so 0.6 is a provisional
  middle. **Calibrate after task 11** with the query below: set the threshold around the
  same-topic p90.
- **Move back, don't drop** (the task allows either): dropping could empty the queue
  offline, and a demoted segment is still a decent fallback.
- **The whole queue is checked, not just the next 3–5.** With batches of 10 the later items
  would otherwise come round again; at this size it costs nothing.
- **The queue and the demoted tail are separate arrays** rather than flags, so "fewer than 3
  left" counts only the preferred queue and refills slot in ahead of the demoted tail.
- **Skips aren't flushed to the server immediately.** Keeping a list of recent skips covers
  the 30 s gap without an extra request per skip.

## Calibration query (after task 11)

Pairwise similarity between approved segments, by whether their primary topic matches:

```sql
WITH s AS (
  SELECT id, embedding, topics[1] AS topic
  FROM segments
  WHERE embedding IS NOT NULL AND review_status = 'approved'
  ORDER BY random() LIMIT 2000
), pairs AS (
  SELECT a.topic = b.topic AS same_topic,
         1 - (a.embedding <=> b.embedding) AS sim
  FROM s a JOIN s b ON a.id < b.id
)
SELECT same_topic, count(*) AS pairs,
       round(percentile_cont(0.5) WITHIN GROUP (ORDER BY sim)::numeric, 2) AS p50,
       round(percentile_cont(0.9) WITHIN GROUP (ORDER BY sim)::numeric, 2) AS p90,
       round(percentile_cont(0.99) WITHIN GROUP (ORDER BY sim)::numeric, 2) AS p99
FROM pairs GROUP BY same_topic;
```

Checked against the dev database (valid SQL; no segments there yet).

## Verification

`npm run check` passes: tsc, ESLint, 55 Jest tests (11 new):

- cosine values and degenerate vectors (empty, zero, mismatched lengths);
- `splitSimilar` respects the threshold and keeps order; the default threshold;
- 200 × 384-dim rerank under 100 ms;
- in the player:
  - a skip moves similar segments behind the rest, then they play in their original order;
  - not-for-me reranks too;
  - with nothing similar, the queue and fetches are unchanged;
  - an all-similar queue fetches a new batch, which plays first;
  - offline with only similar segments left, they still play;
  - a new batch is checked against recent skips;
  - segments without embeddings are left alone.

The test fixtures now give each fake segment its own orthogonal embedding, so earlier
player tests aren't affected by reranking.
