import AsyncStorage from '@react-native-async-storage/async-storage';
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react-native';
import React from 'react';
import { Linking } from 'react-native';

import App from '../App';
import type { OnboardingState, Topic } from '../src/api/types';
import { tokenStore, TOKEN_STORAGE_KEY } from '../src/auth/tokenStore';
import { eventStorageKey } from '../src/player/eventQueue';
import { fakeApi, formFields, newUser } from '../test-utils/fakeApi';

const onboarded = { ...newUser, onboarding_completed: true };

const topics: Topic[] = [
  { id: 1, slug: 'business', name: 'Business', parent_id: null },
  { id: 2, slug: 'science', name: 'Science', parent_id: null },
  { id: 3, slug: 'history', name: 'History', parent_id: null },
];

const onboarding = (
  topicIds: number[],
  familyMode = false,
): OnboardingState => ({
  topic_ids: topicIds,
  family_mode: familyMode,
  onboarding_completed: true,
  subscribed_shows: 0,
  subscription_import: null,
});

function routes(
  overrides: Record<string, Parameters<typeof fakeApi>[0][string]> = {},
) {
  return fakeApi({
    'GET /me': () => ({ status: 200, data: onboarded }),
    'GET /topics': () => ({ status: 200, data: topics }),
    'GET /onboarding': () => ({ status: 200, data: onboarding([1, 2]) }),
    ...overrides,
  });
}

beforeEach(async () => {
  await AsyncStorage.clear();
  await tokenStore.clear();
  await AsyncStorage.setItem(TOKEN_STORAGE_KEY, 'saved-token');
});

async function openSettings() {
  await render(<App />);
  await fireEvent.press(await screen.findByText('Settings'));
  await screen.findByTestId('topic-history');
}

const checked = (slug: string) =>
  screen.getByTestId(`topic-${slug}`).props.accessibilityState.checked;

test('family mode switches on the server', async () => {
  const requests = routes({
    'PATCH /me': req => ({
      status: 200,
      data: { ...onboarded, ...(req.data as object) },
    }),
  });
  await openSettings();
  expect(screen.getByTestId('family-mode').props.value).toBe(false);

  await fireEvent(screen.getByTestId('family-mode'), 'valueChange', true);
  await waitFor(() =>
    expect(screen.getByTestId('family-mode').props.value).toBe(true),
  );
  expect(requests.find(r => r.method === 'PATCH')?.data).toEqual({
    family_mode: true,
  });
  // The cached user is updated too (survives an offline restart).
  const cached = JSON.parse(
    (await AsyncStorage.getItem('podtok.auth.user')) ?? '{}',
  );
  expect(cached.family_mode).toBe(true);
});

test('a failed family mode change stays off and says why', async () => {
  routes({ 'PATCH /me': () => ({ status: 503 }) });
  await openSettings();
  await fireEvent(screen.getByTestId('family-mode'), 'valueChange', true);
  expect(await screen.findByRole('alert')).toBeTruthy();
  expect(screen.getByTestId('family-mode').props.value).toBe(false);
});

test('interests show the saved topics and save changes', async () => {
  const requests = routes({
    'POST /onboarding': req => {
      const ids = (formFields(req.data).topic_ids ?? []).map(Number);
      return { status: 200, data: onboarding(ids) };
    },
  });
  await openSettings();
  expect(checked('business')).toBe(true);
  expect(checked('science')).toBe(true);
  expect(checked('history')).toBe(false);
  expect(screen.getByTestId('save-interests')).toBeDisabled();

  await fireEvent.press(screen.getByTestId('topic-business'));
  await fireEvent.press(screen.getByTestId('topic-history'));
  expect(screen.getByTestId('save-interests')).toBeEnabled();
  await fireEvent.press(screen.getByTestId('save-interests'));

  expect(
    await screen.findByText('Saved. Your next clips will follow these.'),
  ).toBeTruthy();
  const post = requests.find(
    r => r.url === '/onboarding' && r.method === 'POST',
  );
  const fields = formFields(post?.data);
  expect(fields.topic_ids?.map(Number).sort()).toEqual([2, 3]);
  expect(fields.family_mode).toEqual(['false']); // unchanged
  expect(fields.opml_file).toBeUndefined();
  expect(screen.getByTestId('save-interests')).toBeDisabled();
});

test('sign out ends the drive, uploads its events, then clears the token', async () => {
  const userKey = eventStorageKey(onboarded.id);
  await AsyncStorage.setItem(
    userKey,
    JSON.stringify([
      {
        id: 'e1',
        session_id: 's',
        segment_id: 'g',
        type: 'skip',
        ts: new Date(0).toISOString(),
      },
    ]),
  );
  const requests = routes({
    'POST /events': () => ({
      status: 200,
      data: { accepted: 1, inserted: 1, duplicates: 0 },
    }),
  });
  await openSettings();
  await fireEvent.press(screen.getByTestId('sign-out'));
  expect(await screen.findByText('pod_tok')).toBeTruthy();

  const upload = requests.find(r => r.url === '/events');
  expect(upload?.headers.Authorization).toBe('Bearer saved-token');
  expect(JSON.parse((await AsyncStorage.getItem(userKey)) ?? '[]')).toEqual([]);
  expect(await AsyncStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
});

test('about shows the version and opens the legal pages', async () => {
  routes();
  const open = jest.spyOn(Linking, 'openURL').mockResolvedValue(undefined);
  await openSettings();
  expect(screen.getByText(/^pod_tok \d+\.\d+\.\d+$/)).toBeTruthy();
  await fireEvent.press(screen.getByRole('link', { name: 'Privacy policy' }));
  expect(open).toHaveBeenCalledWith(expect.stringContaining('/privacy'));
  open.mockRestore();
});

test('debug: shows queued events and can reset onboarding', async () => {
  routes();
  await openSettings();
  expect(screen.getByTestId('pending-events')).toHaveTextContent(
    'Events waiting to upload: 0',
  );
  await fireEvent.press(screen.getByTestId('reset-onboarding'));
  expect(
    await screen.findByText('What do you like to hear about?'),
  ).toBeTruthy();
});
