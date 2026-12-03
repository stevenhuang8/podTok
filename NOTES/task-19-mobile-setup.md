# Task 19: React Native app setup and navigation

**Status:** done · **Depends on:** 1

## What was built

A React Native 0.88 TypeScript app in `apps/mobile` (New Architecture on). It was scaffolded
with `@react-native-community/cli init PodTok`. On top of that:

- **Navigation** (`src/navigation/RootNavigator.tsx`). `RootNavigator` picks one of three
  navigators from the auth state:
  - signed out → **Auth stack** (`SignIn`, `SignUp`);
  - signed in but `onboarding_completed` false → **Onboarding stack** (`TopicSelection`,
    `OPMLImport`, `FamilyMode`);
  - otherwise → **Main tabs** (`Feed` "Now playing", `Library`, `Settings`).
  - Route params are typed in `navigation/types.ts`.
- **API client** (`src/api/client.ts`):
  - an axios instance with a request interceptor that adds `Authorization: Bearer <jwt>`;
  - a response interceptor that calls a sign-out handler on any 401 for a request that had
    a token;
  - `errorMessage()` for user-facing errors (offline, the server's `detail`, 422).
  - Typed calls in `api/auth.ts` and `api/onboarding.ts`; response types in `api/types.ts`
    mirror the FastAPI models.
- **Auth** (`src/auth/`):
  - `tokenStore` keeps the JWT in AsyncStorage plus an in-memory copy (the interceptor needs
    it synchronously).
  - `AuthProvider` / `useAuth` / `useUser` provide sign-in, sign-up, sign-out and
    `updateUser`, and restore the session on launch via `GET /me`.
- **Screens:**
  - real email sign-in and sign-up forms (shared `EmailAuthForm` with client-side checks);
  - placeholder onboarding screens (replaced in task 20);
  - Feed and Library placeholders;
  - Settings shows the account and has sign out.
- **Theme** (`src/theme.ts`, `src/components/ui.tsx`): black background, white text, amber
  accent. Text is at least 18 pt and touch targets are at least 56 pt. `Screen`, `Title`,
  `Body`, `ErrorText`, `Button` and `TextField` components; React Navigation uses the dark
  theme.
- **Native settings:**
  - bundle ID / application ID `com.podtok.app`;
  - iOS `UIBackgroundModes: audio`, display name `pod_tok`;
  - removed the template's empty `NSLocationWhenInUseUsageDescription`.
- **Dependencies:** `@react-navigation/{native,native-stack,bottom-tabs}`,
  `react-native-screens`, `react-native-safe-area-context`, `react-native-track-player`,
  `@react-native-async-storage/async-storage` (v3), `axios`. Dev: `@testing-library/react-native`
  (v14) + `test-renderer`.
- **Scripts:** `typecheck`, `lint`, `test`, `format`, `check` (all three checks).
- **CI:** a new `mobile` job in `.github/workflows/ci.yml` (Node 24, `npm ci`, typecheck,
  lint, test).

## Verification

`npm run check` passes: tsc, ESLint, and 8 Jest tests that render the whole `App`:

- signed out → sign-in;
- sign up → onboarding → main, with the token persisted and the onboarding request sending
  `Authorization`;
- client-side validation makes no API call;
- an API error appears on the form;
- a stored token restores the session;
- an offline launch uses the cached user;
- a 401 signs out;
- sign out from Settings clears the token.

**Not verified: running on a simulator or device.** This machine has no Xcode (only the
Command Line Tools), no CocoaPods and no Android SDK, so `pod install`, `run-ios` and
`run-android` haven't been run. That is the first thing to do on a machine with the
toolchains; see `apps/mobile/README.md`.

## Decisions

- **Bare React Native CLI, not Expo.** The task says so, and the PRD needs custom native
  CarPlay (Swift) and Android Auto (Kotlin) modules, which are simplest in a bare project.
  `react-native init` is deprecated, so `@react-native-community/cli init` was used.
- **A standalone npm project, not part of an npm workspace with the repo root.** Metro and
  native autolinking work best with the app's own `node_modules`. The root `package.json`
  only holds Task Master. The package was renamed to `podtok-mobile`.
- **Native stack instead of the JS stack** the task mentions: native transitions, and
  `react-native-screens` is needed anyway.
- **The auth gate is driven by state, not by navigating between stacks.** Switching
  navigators on `AuthState` means a sign-out or 401 from anywhere returns to sign-in, and
  onboarding can't be skipped by pressing back.
- **The last-known user is cached as well as the token.** The app is used in cars with poor
  connectivity: if `GET /me` fails without a 401, the app opens with the cached user rather
  than blocking. Only a 401 signs the user out.
- **The token is in AsyncStorage, as the task says.** It's not encrypted at rest. Moving it
  to Keychain/Keystore (e.g. `react-native-keychain`) is a follow-up before release.
- **API URL:** `__DEV__` builds use the simulator's or emulator's route to the host
  (`localhost` / `10.0.2.2`), with a one-line override for physical devices. The production
  URL is a placeholder (`.invalid`) until there's a deployment. No env-file library was
  added.
- **Tests fake only the HTTP transport.** `test-utils/fakeApi` replaces the axios adapter, so
  the interceptors, auth context and navigation are the real code. It lives outside
  `__tests__` because Jest treats every file there as a test suite.
- **Testing Library v14** has an async `render`/`fireEvent`/`unmount` and needs the
  `test-renderer` peer. AsyncStorage v3's own Jest mock and the safe-area mock are loaded in
  `jest.setup.js`. The React Navigation, screens and AsyncStorage packages are added to
  `transformIgnorePatterns`.
- **RN 0.88 is edge-to-edge:** `StatusBar` has no `backgroundColor`; only `barStyle` is set.
- **Track player is installed but not set up yet.** The playback service and player setup
  belong to the feed player (task 21). The background-audio settings are in place now so
  they're not forgotten.
- **Apple and Google sign-in buttons are left out for now.** They need native SDKs and the
  real client IDs (the API returns 503 until `APPLE_CLIENT_IDS` / `GOOGLE_CLIENT_IDS` are
  set). There is a marked spot on the sign-in screen.
