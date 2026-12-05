import { cosine, splitSimilar } from '../src/player/rerank';
import {
  axis,
  makePlayer,
  near,
  segment,
  settle,
} from '../test-utils/fakePlayer';

describe('cosine', () => {
  test('basic values', () => {
    expect(cosine([1, 0], [1, 0])).toBeCloseTo(1);
    expect(cosine([1, 0], [0, 1])).toBeCloseTo(0);
    expect(cosine([1, 0], [-1, 0])).toBeCloseTo(-1);
    expect(cosine([2, 0], [1, 1])).toBeCloseTo(Math.SQRT1_2);
  });
  test('degenerate vectors are not similar to anything', () => {
    expect(cosine([], [])).toBe(0);
    expect(cosine([0, 0], [1, 0])).toBe(0);
    expect(cosine([1, 0], [1, 0, 0])).toBe(0);
  });
});

test('splitSimilar keeps order and uses the threshold', () => {
  const a = segment({ embedding: near(0, 0.95) });
  const b = segment({ embedding: axis(5) });
  const c = segment({ embedding: near(0, 0.81) });
  const d = segment({ embedding: near(0, 0.79) });
  const { kept, demoted } = splitSimilar([a, b, c, d], [axis(0)], 0.8);
  expect(kept).toEqual([b, d]);
  expect(demoted).toEqual([a, c]);
  expect(splitSimilar([a, b], [axis(0)], 0.99).demoted).toEqual([]);
  expect(splitSimilar([a, b], []).kept).toEqual([a, b]);
  // The default threshold (0.6).
  const e = segment({ embedding: near(0, 0.65) });
  const f = segment({ embedding: near(0, 0.55) });
  expect(splitSimilar([e, f], [axis(0)]).demoted).toEqual([e]);
});

test('reranking a realistic queue is fast', () => {
  const dim = 384;
  const rand = () => Array.from({ length: dim }, () => Math.random() - 0.5);
  const queue = Array.from({ length: 200 }, () =>
    segment({ embedding: rand() }),
  );
  const avoid = Array.from({ length: 5 }, rand);
  const started = Date.now();
  splitSimilar(queue, avoid);
  expect(Date.now() - started).toBeLessThan(100);
});

describe('on-device rerank in the player', () => {
  /** Queue: s0 (playing), then 4 more; s1 and s3 are near s0. */
  function similarQueue() {
    const s0 = segment({ embedding: axis(0) });
    const s1 = segment({ embedding: near(0, 0.9) });
    const s2 = segment({ embedding: axis(7) });
    const s3 = segment({ embedding: near(0, 0.85) });
    const s4 = segment({ embedding: axis(9) });
    const s5 = segment({ embedding: axis(11) });
    const s6 = segment({ embedding: axis(13) });
    return [s0, s1, s2, s3, s4, s5, s6];
  }

  test('a skip moves similar segments behind the rest', async () => {
    const segs = similarQueue();
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await p.player.skip();

    expect(p.player.getState().current).toEqual(segs[2]); // not s1
    expect(p.events.of('skip')[0].metadata).toEqual({ reranked: 2 });
    const order: string[] = [];
    for (let i = 0; i < 5; i++) {
      p.clock.t += 10_000; // not a double press
      await p.player.skip();
      order.push(p.player.getState().current!.id);
    }
    // s4, s5, s6, then the demoted ones in their original order.
    expect(order).toEqual(
      [segs[4], segs[5], segs[6], segs[1], segs[3]].map(s => s.id),
    );
  });

  test('not-for-me reranks too', async () => {
    const segs = similarQueue();
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await p.player.notForMe();
    expect(p.player.getState().current).toEqual(segs[2]);
    expect(p.events.of('not_for_me')[0].metadata).toEqual({ reranked: 2 });
  });

  test('a skip with nothing similar changes nothing', async () => {
    const segs = Array.from({ length: 6 }, () => segment());
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await p.player.skip();
    expect(p.player.getState().current).toEqual(segs[1]);
    expect(p.events.of('skip')[0].metadata).toEqual({ reranked: 0 });
    expect(p.feeds).toHaveLength(1);
  });

  test('when every queued segment is similar, a new batch is fetched first', async () => {
    const s0 = segment({ embedding: axis(0) });
    const similar = [0.9, 0.88, 0.86, 0.84].map(x =>
      segment({ embedding: near(0, x) }),
    );
    const fresh = Array.from({ length: 5 }, () => segment());
    const p = makePlayer([[s0, ...similar], fresh]);
    await p.player.startDrive();
    await p.player.skip();
    await settle();

    expect(p.feeds).toHaveLength(2);
    expect(p.player.getState().current).toEqual(fresh[0]);
    expect(p.player.getState().upcoming).toBe(4 + 4); // 4 fresh, then the demoted
  });

  test('offline with only similar segments left, they still play', async () => {
    const s0 = segment({ embedding: axis(0) });
    const s1 = segment({ embedding: near(0, 0.9) });
    const p = makePlayer([[s0, s1]]); // the next fetch returns nothing
    await p.player.startDrive();
    await p.player.skip();
    expect(p.player.getState().current).toEqual(s1);
  });

  test('new batches are checked against recent skips', async () => {
    const s0 = segment({ embedding: axis(0) });
    const others = [segment(), segment()];
    const echo = segment({ embedding: near(0, 0.95) }); // arrives after the skip
    const later = segment();
    const p = makePlayer([
      [s0, ...others],
      [echo, later],
    ]);
    await p.player.startDrive();
    await p.player.skip(); // queue drops below 3: refill
    await settle();

    const order: string[] = [p.player.getState().current!.id];
    for (let i = 0; i < 3; i++) {
      p.clock.t += 10_000;
      await p.player.skip();
      order.push(p.player.getState().current!.id);
    }
    expect(order).toEqual([others[0], others[1], later, echo].map(s => s.id));
  });

  test('segments without embeddings are left alone', async () => {
    const s0 = segment({ embedding: [] });
    const s1 = segment({ embedding: [] });
    const p = makePlayer([[s0, s1, segment(), segment()]]);
    await p.player.startDrive();
    await p.player.skip();
    expect(p.player.getState().current).toEqual(s1);
  });
});
