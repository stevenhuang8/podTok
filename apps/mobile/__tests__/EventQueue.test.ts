import AsyncStorage from '@react-native-async-storage/async-storage';
import { AxiosError } from 'axios';

import type { PlaybackEvent } from '../src/api/types';
import {
  BATCH_SIZE,
  EventQueue,
  eventStorageKey,
} from '../src/player/eventQueue';
import { cacheFileName } from '../src/player/audioCache';

const STORAGE_KEY = 'podtok.events.v1'; // the default key (tests construct EventQueue without a user)

const event = (type: PlaybackEvent['type'] = 'play') => ({
  type,
  session_id: 's',
  segment_id: 'seg',
});

function httpError(status: number) {
  return new AxiosError('x', String(status), undefined, undefined, {
    status,
    statusText: '',
    headers: {},
    config: {} as never,
    data: {},
  });
}

beforeEach(async () => {
  await AsyncStorage.clear();
});

test('events get an id and a timestamp and are uploaded in batches of 100', async () => {
  const sent: PlaybackEvent[][] = [];
  const q = new EventQueue(async batch => {
    sent.push(batch);
  });
  for (let i = 0; i < BATCH_SIZE + 5; i++) {
    q.log(event());
  }
  await q.flush();
  expect(sent.map(b => b.length)).toEqual([100, 5]);
  const [first] = sent[0];
  expect(first.id).toMatch(
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
  );
  expect(new Date(first.ts).getTime()).not.toBeNaN();
  expect(new Set(sent.flat().map(e => e.id)).size).toBe(105);
  expect(q.size).toBe(0);
});

test('events survive a restart until they are uploaded', async () => {
  const q = new EventQueue(async () => {
    throw httpError(503);
  });
  q.log(event('skip'));
  await q.flush();
  expect(q.size).toBe(1);
  await new Promise<void>(r => setImmediate(r));

  const sent: PlaybackEvent[] = [];
  const later = new EventQueue(async batch => {
    sent.push(...batch);
  });
  later.log(event('complete'));
  await later.flush();
  expect(sent.map(e => e.type)).toEqual(['skip', 'complete']);
  await new Promise<void>(r => setImmediate(r));
  expect(JSON.parse((await AsyncStorage.getItem(STORAGE_KEY)) ?? '[]')).toEqual(
    [],
  );
});

test('offline keeps events; a rejected batch is dropped', async () => {
  let fail: unknown = new Error('Network Error');
  const sent: PlaybackEvent[] = [];
  const q = new EventQueue(async batch => {
    if (fail) {
      throw fail;
    }
    sent.push(...batch);
  });
  q.log(event());
  await q.flush();
  expect(q.size).toBe(1);

  fail = httpError(422);
  await q.flush();
  expect(q.size).toBe(0);
  expect(sent).toHaveLength(0);
});

test('concurrent flushes share one upload', async () => {
  let calls = 0;
  const q = new EventQueue(async () => {
    calls += 1;
  });
  q.log(event());
  await Promise.all([q.flush(), q.flush()]);
  expect(calls).toBe(1);
});

test('cache file names are stable, distinct and keep the extension', () => {
  const a = cacheFileName('https://cdn.test/a/seg.mp3?sig=1');
  expect(a).toBe(cacheFileName('https://cdn.test/a/seg.mp3?sig=1'));
  expect(a).not.toBe(cacheFileName('https://cdn.test/a/seg.mp3?sig=2'));
  expect(a).toMatch(/\.mp3$/);
  expect(cacheFileName('https://cdn.test/x')).toMatch(/\.audio$/);
});

test("one user's unsent events are never sent with another user's queue", async () => {
  const a = new EventQueue(async () => {
    throw httpError(503);
  }, eventStorageKey('user-a'));
  a.log(event('skip'));
  await a.flush();
  await new Promise<void>(r => setImmediate(r));

  const sentByB: PlaybackEvent[] = [];
  const b = new EventQueue(async batch => {
    sentByB.push(...batch);
  }, eventStorageKey('user-b'));
  b.log(event('complete'));
  await b.flush();
  expect(sentByB.map(e => e.type)).toEqual(['complete']);
  expect(b.recent.map(e => e.type)).toEqual(['complete']);

  const sentByA: PlaybackEvent[] = [];
  const aAgain = new EventQueue(async batch => {
    sentByA.push(...batch);
  }, eventStorageKey('user-a'));
  await aAgain.flush();
  expect(sentByA.map(e => e.type)).toEqual(['skip']);
});
