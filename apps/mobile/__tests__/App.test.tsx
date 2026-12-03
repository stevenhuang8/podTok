import AsyncStorage from '@react-native-async-storage/async-storage';
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react-native';
import React from 'react';

import App from '../App';
import { tokenStore, TOKEN_STORAGE_KEY } from '../src/auth/tokenStore';
import { fakeApi, newUser, tokenFor } from '../test-utils/fakeApi';

const onboarded = { ...newUser, onboarding_completed: true };

beforeEach(async () => {
  await AsyncStorage.clear();
  await tokenStore.clear();
});

async function signUpThroughUi(
  email = 'driver@example.com',
  password = 'hunter22!',
) {
  await screen.findByText('pod_tok');
  await fireEvent.press(screen.getByText('New here? Create an account'));
  await screen.findByText('Takes a minute. Do it while parked.');
  await fireEvent.changeText(screen.getByTestId('email'), email);
  await fireEvent.changeText(screen.getByTestId('password'), password);
  await fireEvent.press(screen.getByTestId('submit'));
}

test('signed out users see sign-in', async () => {
  fakeApi({});
  await render(<App />);
  expect(await screen.findByText('pod_tok')).toBeTruthy();
  expect(screen.getByText('Sign in')).toBeTruthy();
});

test('sign up -> onboarding -> main app', async () => {
  const requests = fakeApi({
    'POST /auth/signup': () => ({ status: 201, data: tokenFor(newUser) }),
    'POST /onboarding': () => ({
      status: 200,
      data: {
        topic_ids: [],
        family_mode: false,
        onboarding_completed: true,
        subscribed_shows: 0,
        subscription_import: null,
      },
    }),
  });
  await render(<App />);
  await signUpThroughUi();

  // Onboarding (signed up users have not completed it).
  expect(await screen.findByText('Pick your topics')).toBeTruthy();
  expect(await AsyncStorage.getItem(TOKEN_STORAGE_KEY)).toBe('jwt-token');
  expect(requests[0].data).toEqual({
    email: 'driver@example.com',
    password: 'hunter22!',
  });

  await fireEvent.press(screen.getByText('Next'));
  await fireEvent.press(await screen.findByText('Next'));
  await fireEvent.press(await screen.findByTestId('finish'));

  expect(
    await screen.findByText('The drive feed player arrives in task 21.'),
  ).toBeTruthy();
  const onboarding = requests.find(r => r.url === '/onboarding')!;
  expect(onboarding.headers.Authorization).toBe('Bearer jwt-token');
});

test('sign-up validation happens before calling the API', async () => {
  const requests = fakeApi({});
  await render(<App />);
  await signUpThroughUi('driver@example.com', 'short');
  expect(await screen.findByText(/at least 8 characters/)).toBeTruthy();
  expect(requests).toHaveLength(0);
});

test('API errors are shown on the form', async () => {
  fakeApi({
    'POST /auth/signin': () => ({
      status: 401,
      data: { detail: 'Incorrect email or password' },
    }),
  });
  await render(<App />);
  await screen.findByText('pod_tok');
  await fireEvent.changeText(screen.getByTestId('email'), 'driver@example.com');
  await fireEvent.changeText(screen.getByTestId('password'), 'wrong-password');
  await fireEvent.press(screen.getByTestId('submit'));
  expect(await screen.findByText('Incorrect email or password')).toBeTruthy();
});

test('stored token restores the session into the main app', async () => {
  await AsyncStorage.setItem(TOKEN_STORAGE_KEY, 'saved-token');
  const requests = fakeApi({
    'GET /me': () => ({ status: 200, data: onboarded }),
  });
  await render(<App />);
  expect(await screen.findByText('Library')).toBeTruthy();
  expect(requests[0].headers.Authorization).toBe('Bearer saved-token');
});

test('offline launch falls back to the cached user', async () => {
  fakeApi({
    'POST /auth/signin': () => ({ status: 200, data: tokenFor(onboarded) }),
  });
  const first = await render(<App />);
  await screen.findByText('pod_tok');
  await fireEvent.changeText(screen.getByTestId('email'), 'driver@example.com');
  await fireEvent.changeText(screen.getByTestId('password'), 'hunter22!');
  await fireEvent.press(screen.getByTestId('submit'));
  await screen.findByText('Library');
  await first.unmount();

  fakeApi({ 'GET /me': () => ({ status: 503 }) }); // server unreachable
  await render(<App />);
  expect(await screen.findByText('Library')).toBeTruthy();
});

test('an expired token signs the user out', async () => {
  await AsyncStorage.setItem(TOKEN_STORAGE_KEY, 'expired');
  fakeApi({
    'GET /me': () => ({
      status: 401,
      data: { detail: 'Invalid or expired token' },
    }),
  });
  await render(<App />);
  expect(await screen.findByText('pod_tok')).toBeTruthy();
  await waitFor(async () =>
    expect(await AsyncStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull(),
  );
});

test('sign out from settings clears the token', async () => {
  await AsyncStorage.setItem(TOKEN_STORAGE_KEY, 'saved-token');
  fakeApi({ 'GET /me': () => ({ status: 200, data: onboarded }) });
  await render(<App />);
  await fireEvent.press(await screen.findByText('Settings'));
  await fireEvent.press(await screen.findByTestId('sign-out'));
  expect(await screen.findByText('pod_tok')).toBeTruthy();
  expect(await AsyncStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
  expect(tokenStore.get()).toBeNull();
});
