import AsyncStorage from '@react-native-async-storage/async-storage';
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import React from 'react';
import TrackPlayer from 'react-native-track-player';

import App from '../App';
import type { LibraryItem } from '../src/api/types';
import { tokenStore, TOKEN_STORAGE_KEY } from '../src/auth/tokenStore';
import { fakeApi, newUser } from '../test-utils/fakeApi';

const onboarded = { ...newUser, onboarding_completed: true };

const item = (n: number, over: Partial<LibraryItem> = {}): LibraryItem => ({
  episode_id: `00000000-0000-4000-8000-00000000000${n}`,
  title: `Episode ${n}`,
  show_id: 'show',
  show_title: `Show ${n}`,
  artwork_url: null,
  audio_url: `https://cdn.test/ep-${n}.mp3`,
  duration_ms: 3_600_000,
  position_ms: 0,
  saved_at: new Date(0).toISOString(),
  ...over,
});

beforeEach(async () => {
  await AsyncStorage.clear();
  await tokenStore.clear();
  await AsyncStorage.setItem(TOKEN_STORAGE_KEY, 'saved-token');
});

async function openLibrary() {
  await render(<App />);
  await fireEvent.press(await screen.findByText('Library'));
}

test('lists saved episodes with progress', async () => {
  fakeApi({
    'GET /me': () => ({ status: 200, data: onboarded }),
    'GET /library': () => ({
      status: 200,
      data: [item(1, { position_ms: 1_800_000 }), item(2)],
    }),
  });
  await openLibrary();
  expect(await screen.findByText('Episode 1')).toBeTruthy();
  expect(screen.getByText('Episode 2')).toBeTruthy();
  expect(screen.getByText('Show 1 · 30:00 left')).toBeTruthy();
  expect(screen.getByText('Show 2 · 60:00')).toBeTruthy();
  expect(screen.getByTestId(`progress-${item(1).episode_id}`)).toBeTruthy();
  expect(screen.queryByTestId(`progress-${item(2).episode_id}`)).toBeNull();
});

test('an empty library explains how to save', async () => {
  fakeApi({
    'GET /me': () => ({ status: 200, data: onboarded }),
    'GET /library': () => ({ status: 200, data: [] }),
  });
  await openLibrary();
  expect(await screen.findByTestId('library-empty')).toBeTruthy();
});

test('tapping an episode resumes it in the player', async () => {
  const saved = item(1, { position_ms: 600_000 });
  fakeApi({
    'GET /me': () => ({ status: 200, data: onboarded }),
    'GET /library': () => ({ status: 200, data: [saved] }),
  });
  await openLibrary();
  await fireEvent.press(await screen.findByTestId(`play-${saved.episode_id}`));

  expect(await screen.findByText('From your library')).toBeTruthy();
  expect(screen.getByTestId('segment-title')).toHaveTextContent('Episode 1');
  expect(TrackPlayer.load).toHaveBeenCalledWith(
    expect.objectContaining({ url: saved.audio_url, title: 'Episode 1' }),
  );
  expect(TrackPlayer.seekTo).toHaveBeenCalledWith(600); // seconds
  expect(screen.getByTestId('leave-episode')).toHaveTextContent('Stop');
});

test('removing an episode deletes it on the server', async () => {
  let library = [item(1), item(2)];
  const requests = fakeApi({
    'GET /me': () => ({ status: 200, data: onboarded }),
    'GET /library': () => ({ status: 200, data: library }),
    [`DELETE /library/${item(1).episode_id}`]: () => {
      library = library.slice(1);
      return { status: 204 };
    },
    [`DELETE /library/${item(2).episode_id}`]: () => ({ status: 204 }),
  });
  await openLibrary();
  const row = await screen.findByTestId(`library-${item(1).episode_id}`);
  // The row's "Remove" accessibility action (what screen readers offer for the swipe).
  await act(async () => {
    row.props.onAccessibilityAction({ nativeEvent: { actionName: 'delete' } });
  });
  expect(screen.queryByText('Episode 1')).toBeNull();
  expect(screen.getByText('Episode 2')).toBeTruthy();
  expect(requests.some(r => r.method === 'DELETE')).toBe(true);

  // The revealed Remove button does the same.
  await fireEvent.press(
    screen.getByTestId(`library-${item(2).episode_id}-remove`),
  );
  expect(screen.queryByText('Episode 2')).toBeNull();
});

test('a failed removal puts the episode back in its place', async () => {
  fakeApi({
    'GET /me': () => ({ status: 200, data: onboarded }),
    'GET /library': () => ({
      status: 200,
      data: [item(1), item(2), item(3)],
    }),
    [`DELETE /library/${item(2).episode_id}`]: () => ({ status: 503 }),
  });
  await openLibrary();
  await fireEvent.press(
    await screen.findByTestId(`library-${item(2).episode_id}-remove`),
  );
  expect(await screen.findByText('Episode 2')).toBeTruthy();
  const titles = screen.getAllByText(/^Episode \d$/).map(t => t.props.children);
  expect(titles).toEqual(['Episode 1', 'Episode 2', 'Episode 3']);
});

test('pull to refresh reloads', async () => {
  let library = [item(1)];
  fakeApi({
    'GET /me': () => ({ status: 200, data: onboarded }),
    'GET /library': () => ({ status: 200, data: library }),
  });
  await openLibrary();
  await screen.findByText('Episode 1');
  library = [item(1), item(2)];
  const list = screen.getByTestId('library-list');
  await act(async () => {
    await list.props.refreshControl.props.onRefresh();
  });
  expect(await screen.findByText('Episode 2')).toBeTruthy();
});

test('a load error can be retried', async () => {
  let fail = true;
  fakeApi({
    'GET /me': () => ({ status: 200, data: onboarded }),
    'GET /library': () =>
      fail ? { status: 503 } : { status: 200, data: [item(1)] },
  });
  await openLibrary();
  await screen.findByText('Try again');
  fail = false;
  await fireEvent.press(screen.getByText('Try again'));
  expect(await screen.findByText('Episode 1')).toBeTruthy();
});
