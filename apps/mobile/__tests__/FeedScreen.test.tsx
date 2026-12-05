import AsyncStorage from '@react-native-async-storage/async-storage';
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import React from 'react';

import {
  continueEpisode,
  endSession,
  saveToLibrary,
  startSession,
} from '../src/api/drive';
import { fetchFeed } from '../src/api/feed';
import { EventQueue } from '../src/player/eventQueue';
import { PlayerProvider } from '../src/player/PlayerContext';
import { PlayerController } from '../src/player/PlayerController';
import { FeedScreen, formatTime } from '../src/screens/main/FeedScreen';
import { fakeApi } from '../test-utils/fakeApi';
import {
  FakeEngine,
  MemoryCache,
  segment,
  settle,
} from '../test-utils/fakePlayer';

const SESSION = {
  id: '33333333-3333-4333-8333-333333333333',
  started_at: new Date(0).toISOString(),
  ended_at: null,
  expected_duration_ms: null,
  route_type: null,
  session_intent_topic: null,
};

/** The real API calls and event queue over a faked HTTP transport; fake audio. */
function setup() {
  const segs = Array.from({ length: 5 }, () => segment());
  const requests = fakeApi({
    'POST /sessions': () => ({ status: 201, data: SESSION }),
    [`PATCH /sessions/${SESSION.id}`]: () => ({ status: 200, data: SESSION }),
    'GET /feed': () => ({
      status: 200,
      data: { session_id: SESSION.id, segments: segs },
    }),
    'POST /events': req => {
      const n = (req.data as { events: unknown[] }).events.length;
      return { status: 200, data: { accepted: n, inserted: n, duplicates: 0 } };
    },
    'POST /library': () => ({ status: 201, data: {} }),
  });
  const engine = new FakeEngine();
  const events = new EventQueue();
  const player = new PlayerController({
    engine,
    cache: new MemoryCache(),
    events,
    api: {
      startSession,
      endSession,
      fetchFeed,
      continueEpisode,
      saveToLibrary,
    },
    every: () => () => undefined,
  });
  return { segs, requests, engine, events, player };
}

beforeEach(async () => {
  await AsyncStorage.clear();
});

test('start a drive, hear the intro, skip, save, end the drive', async () => {
  const { segs, requests, engine, player } = setup();
  await render(
    <PlayerProvider player={player}>
      <FeedScreen />
    </PlayerProvider>,
  );

  await fireEvent.press(screen.getByTestId('start-drive'));
  expect(await screen.findByText(segs[0].title!)).toBeTruthy();
  expect(screen.getByTestId('phase')).toHaveTextContent('Intro');
  expect(screen.getByTestId('show-name')).toHaveTextContent(segs[0].show_name);
  const feedRequest = requests.find(r => r.url === '/feed');
  expect(feedRequest?.headers).toBeDefined();

  await act(async () => {
    engine.end(); // intro finished
    await settle();
  });
  expect(screen.queryByTestId('phase')).toBeNull(); // the segment itself

  await fireEvent.press(screen.getByTestId('save'));
  expect(await screen.findByText('Saved to your library')).toBeTruthy();
  expect(requests.find(r => r.url === '/library')?.data).toEqual({
    episode_id: segs[0].episode_id,
    position_ms: segs[0].start_ms,
  });

  await fireEvent.press(screen.getByTestId('skip'));
  expect(await screen.findByText(segs[1].title!)).toBeTruthy();

  await fireEvent.press(screen.getByTestId('end-drive'));
  expect(await screen.findByTestId('start-drive')).toBeTruthy();
  await act(settle);

  const posted = requests
    .filter(r => r.url === '/events')
    .flatMap(r => (r.data as { events: Array<{ type: string }> }).events)
    .map(e => e.type);
  expect(posted).toEqual([
    'drive_start',
    'shown',
    'intro_heard',
    'save',
    'skip',
    'shown',
    'drive_end',
  ]);
  expect(requests.some(r => r.method === 'PATCH')).toBe(true);
});

test('a failed start shows an error and can be retried', async () => {
  const { player } = setup();
  fakeApi({ 'POST /sessions': () => ({ status: 503 }) });
  await render(
    <PlayerProvider player={player}>
      <FeedScreen />
    </PlayerProvider>,
  );
  await fireEvent.press(screen.getByTestId('start-drive'));
  expect(await screen.findByText(/Couldn't start the drive/)).toBeTruthy();
  expect(screen.getByTestId('start-drive')).toBeTruthy();
});

test('formatTime', () => {
  expect(formatTime(0)).toBe('0:00');
  expect(formatTime(65_400)).toBe('1:05');
  expect(formatTime(-5)).toBe('0:00');
});
