import AsyncStorage from '@react-native-async-storage/async-storage';
import { pick } from '@react-native-documents/picker';
import { fireEvent, render, screen } from '@testing-library/react-native';
import React from 'react';

import App from '../App';
import type { OnboardingState, Topic } from '../src/api/types';
import { tokenStore, TOKEN_STORAGE_KEY } from '../src/auth/tokenStore';
import {
  type FakeRequest,
  fakeApi,
  formFields,
  newUser,
} from '../test-utils/fakeApi';

const mockPick = pick as jest.Mock;

const TOPICS: Topic[] = [
  'Business',
  'Science',
  'History',
  'Comedy',
  'Sports',
].map((name, i) => ({
  id: i + 1,
  slug: name.toLowerCase(),
  name,
  parent_id: null,
}));

const done = (over: Partial<OnboardingState> = {}): OnboardingState => ({
  topic_ids: [],
  family_mode: false,
  onboarding_completed: true,
  subscribed_shows: 0,
  subscription_import: null,
  ...over,
});

let requests: FakeRequest[];

function serve(onboardingStatus = 200) {
  requests = fakeApi({
    'GET /me': () => ({ status: 200, data: newUser }),
    'GET /topics': () => ({ status: 200, data: TOPICS }),
    'POST /onboarding': () =>
      onboardingStatus === 200
        ? { status: 200, data: done() }
        : { status: onboardingStatus, data: { detail: 'File is not OPML' } },
  });
}

beforeEach(async () => {
  await AsyncStorage.clear();
  await tokenStore.clear();
  await AsyncStorage.setItem(TOKEN_STORAGE_KEY, 'saved-token');
  mockPick.mockReset();
});

const onboardingRequest = () => requests.find(r => r.url === '/onboarding')!;

async function pickTopics(...slugs: string[]) {
  for (const slug of slugs) {
    await fireEvent.press(await screen.findByTestId(`topic-${slug}`));
  }
}

test('requires three topics before Next is enabled', async () => {
  serve();
  await render(<App />);
  expect(await screen.findByText('Business')).toBeTruthy();
  expect(screen.getByLabelText('Step 1 of 3')).toBeTruthy();

  const next = () => screen.getByTestId('topics-next');
  expect(screen.getByText('Pick 3 more')).toBeTruthy();
  expect(next().props.accessibilityState.disabled).toBe(true);

  await pickTopics('science', 'history');
  expect(screen.getByText('Pick 1 more')).toBeTruthy();
  await pickTopics('science'); // deselect
  expect(screen.getByText('Pick 2 more')).toBeTruthy();
  await pickTopics('science', 'comedy');
  expect(next().props.accessibilityState.disabled).toBe(false);
  expect(
    screen.getByTestId('topic-comedy').props.accessibilityState.checked,
  ).toBe(true);
});

test('full onboarding with OPML and family mode', async () => {
  serve();
  mockPick.mockResolvedValue([
    {
      uri: 'file:///tmp/subs.opml',
      name: 'subs.opml',
      type: 'text/x-opml',
    },
  ]);
  await render(<App />);
  await pickTopics('business', 'science', 'sports');
  await fireEvent.press(screen.getByTestId('topics-next'));

  expect(await screen.findByLabelText('Step 2 of 3')).toBeTruthy();
  await fireEvent.press(screen.getByTestId('choose-opml'));
  expect(await screen.findByText('📄 subs.opml')).toBeTruthy();
  await fireEvent.press(screen.getByTestId('opml-next'));

  expect(await screen.findByLabelText('Step 3 of 3')).toBeTruthy();
  await fireEvent(screen.getByTestId('family-mode'), 'valueChange', true);
  await fireEvent.press(screen.getByTestId('finish'));

  expect(await screen.findByText('Library')).toBeTruthy(); // main app
  const fields = formFields(onboardingRequest().data);
  expect(fields.topic_ids).toEqual(['1', '2', '5']);
  expect(fields.family_mode).toEqual(['true']);
  expect(fields.opml_file).toEqual([
    { uri: 'file:///tmp/subs.opml', name: 'subs.opml', type: 'text/x-opml' },
  ]);

  // Onboarding is remembered locally: a relaunch goes straight to the app offline.
  fakeApi({ 'GET /me': () => ({ status: 503 }) });
  await render(<App />);
  expect(await screen.findByText('Library')).toBeTruthy();
});

test('OPML step is optional and rejects non-OPML files', async () => {
  serve();
  mockPick.mockResolvedValue([
    { uri: 'file:///tmp/photo.jpg', name: 'photo.jpg', type: 'image/jpeg' },
  ]);
  await render(<App />);
  await pickTopics('business', 'science', 'history');
  await fireEvent.press(screen.getByTestId('topics-next'));

  await fireEvent.press(await screen.findByTestId('choose-opml'));
  expect(
    await screen.findByText(/doesn’t look like an OPML file/),
  ).toBeTruthy();

  mockPick.mockRejectedValue({ code: 'OPERATION_CANCELED' });
  await fireEvent.press(screen.getByTestId('choose-opml'));
  expect(screen.queryByText('Couldn’t open that file.')).toBeNull();

  expect(screen.getByText('Skip')).toBeTruthy();
  await fireEvent.press(screen.getByTestId('opml-next'));
  await fireEvent.press(await screen.findByTestId('finish'));
  await screen.findByText('Library');

  const fields = formFields(onboardingRequest().data);
  expect(fields.family_mode).toEqual(['false']);
  expect(fields.opml_file).toBeUndefined();
});

test('back navigation keeps earlier choices', async () => {
  serve();
  await render(<App />);
  await pickTopics('business', 'science', 'history');
  await fireEvent.press(screen.getByTestId('topics-next'));
  await screen.findByLabelText('Step 2 of 3');
  await fireEvent.press(screen.getByTestId('opml-next'));
  await screen.findByLabelText('Step 3 of 3');

  await fireEvent.press(screen.getByTestId('back'));
  await screen.findByLabelText('Step 2 of 3');
  await fireEvent.press(screen.getByTestId('back'));
  await screen.findByLabelText('Step 1 of 3');
  expect(
    screen.getByTestId('topic-science').props.accessibilityState.checked,
  ).toBe(true);
  expect(screen.getByText('Next')).toBeTruthy();
});

test('skipping onboarding from the first screen', async () => {
  serve();
  await render(<App />);
  await screen.findByText('Business');
  await fireEvent.press(screen.getByTestId('skip-onboarding'));
  expect(await screen.findByText('Library')).toBeTruthy();
  const fields = formFields(onboardingRequest().data);
  expect(fields.topic_ids).toBeUndefined();
  expect(fields.family_mode).toEqual(['false']);
});

test('server rejection is shown and the user stays in onboarding', async () => {
  serve(400);
  await render(<App />);
  await screen.findByText('Business');
  await fireEvent.press(screen.getByTestId('skip-onboarding'));
  expect(await screen.findByText('File is not OPML')).toBeTruthy();
  expect(screen.getByText('Business')).toBeTruthy();
});

test('topics that fail to load can be retried', async () => {
  let calls = 0;
  requests = fakeApi({
    'GET /me': () => ({ status: 200, data: newUser }),
    'GET /topics': () =>
      ++calls === 1
        ? { status: 500, data: { detail: 'Server error, try again' } }
        : { status: 200, data: TOPICS },
  });
  await render(<App />);
  expect(await screen.findByText('Server error, try again')).toBeTruthy();
  await fireEvent.press(screen.getByText('Try again'));
  expect(await screen.findByText('Business')).toBeTruthy();
});
