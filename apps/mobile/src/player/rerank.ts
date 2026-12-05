import type { FeedSegment } from '../api/types';

/**
 * Cosine similarity above this to a skipped segment moves a queued segment back.
 *
 * The task suggests 0.8, but with all-MiniLM-L6-v2 (the segment embedder) passages on the
 * same subject score only ~0.4 and unrelated ones ~0, so 0.8 would only catch near
 * duplicates. 0.6 is a provisional middle; calibrate it on the real catalog after task 11
 * (query in NOTES/task-22-on-device-rerank.md).
 */
export const SIMILARITY_THRESHOLD = 0.6;
/** How many recent skips new feed batches are also checked against. */
export const RECENT_SKIPS = 5;

/** Cosine similarity; 0 for empty, zero or mismatched vectors. */
export function cosine(a: readonly number[], b: readonly number[]): number {
  if (a.length === 0 || a.length !== b.length) {
    return 0;
  }
  let dot = 0;
  let na = 0;
  let nb = 0;
  for (let i = 0; i < a.length; i++) {
    dot += a[i] * b[i];
    na += a[i] * a[i];
    nb += b[i] * b[i];
  }
  return na === 0 || nb === 0 ? 0 : dot / Math.sqrt(na * nb);
}

/** Highest similarity of `segment` to any of `avoid`. */
export function maxSimilarity(
  segment: FeedSegment,
  avoid: ReadonlyArray<readonly number[]>,
): number {
  let best = -1;
  for (const v of avoid) {
    best = Math.max(best, cosine(segment.embedding, v));
  }
  return best;
}

/**
 * Split `queue` into segments to keep in order and segments too similar to something the
 * listener skipped. Both keep their original relative order.
 */
export function splitSimilar(
  queue: readonly FeedSegment[],
  avoid: ReadonlyArray<readonly number[]>,
  threshold = SIMILARITY_THRESHOLD,
): { kept: FeedSegment[]; demoted: FeedSegment[] } {
  const kept: FeedSegment[] = [];
  const demoted: FeedSegment[] = [];
  for (const s of queue) {
    (avoid.length > 0 && maxSimilarity(s, avoid) > threshold
      ? demoted
      : kept
    ).push(s);
  }
  return { kept, demoted };
}
