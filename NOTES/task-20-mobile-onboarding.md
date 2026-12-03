# Task 20: Mobile onboarding (topics, OPML import, family mode)

**Status:** done · **Depends on:** 19, 13

## What was built

Three onboarding screens in `apps/mobile/src/screens/onboarding/OnboardingScreens.tsx`, each
with a "1/3, 2/3, 3/3" progress bar:

1. **TopicSelection**
   - Loads `GET /topics` and shows the top-level topics as a two-column grid of cards
     (icon + name).
   - Cards are multi-select (`accessibilityRole="checkbox"`, checked state).
   - Next is disabled until at least 3 topics are chosen, and its label counts down
     ("Pick 2 more").
   - A loading spinner, plus an error with **Try again** if topics fail to load.
   - **"Skip setup, start listening"** submits an empty onboarding and goes straight to the
     app.
2. **OPMLImport** (optional)
   - **Choose OPML file** opens the system file picker (`@react-native-documents/picker`).
   - It accepts `.opml`/`.xml`, shows the chosen file with **Remove**, and the main button
     reads **Skip** or **Next**.
   - Cancelling the picker is silent.
3. **FamilyMode**
   - A "Filter explicit content" switch; the whole row is tappable.
   - **Finish** sends `POST /onboarding` as multipart: repeated `topic_ids`, `family_mode`,
     and `opml_file` as `{uri, name, type}`.

Steps 2 and 3 have a **Back** button; choices are kept on the way back. After a successful
submit, `useFinishOnboarding` stores the returned `family_mode` / `onboarding_completed` in the
cached user. The root navigator then switches to the main tabs by itself, and that state
survives a relaunch, including an offline one. Server errors (e.g. "File is not OPML") are
shown inline, and the user stays in onboarding.

## How

- `useFinishOnboarding.ts` is shared by Skip and Finish. It submits, updates the auth
  context, and tracks busy and error state.
- `topicEmoji.ts` maps each seeded topic slug to an emoji icon, with a fallback.
- `api/onboarding.ts` (from task 19) builds the multipart `FormData`.
- New dependency: `@react-native-documents/picker` (v12, native module).
- **Tests (`__tests__/Onboarding.test.tsx`, 7 tests, rendering the whole `App`):**
  - the minimum-3 rule (select, deselect, Next disabled, checked state);
  - the full flow with OPML + family mode, checking the exact multipart fields and that a
    relaunch while offline goes straight to the app;
  - a non-OPML file is rejected, a cancelled picker is silent, and skipping the OPML step
    sends no file;
  - Back navigation keeps the chosen topics;
  - skipping from the first screen;
  - a server rejection is shown and the user stays in onboarding;
  - a failed topic load can be retried.
- `App.test.tsx`'s sign-up → onboarding → main test now goes through the real skip path.
- `npm run check` (tsc, ESLint, 15 Jest tests) passes. Not run on a device or simulator (no
  Xcode or Android SDK on this machine; see task 19).

## Decisions

- **Choices are passed between screens as route params** (`topicIds`, then
  `{topicIds, opml}`), and nothing is sent until Finish. That means a single
  `POST /onboarding`, no half-finished server state, and Back just works. The param types
  were defined in task 19.
- **"Onboarding completed" is stored in the cached user** in AsyncStorage (from task 19),
  not in a separate flag, so there is one source of truth with the server's
  `onboarding_completed`.
- **Skip is on the first screen**, as the task says, and also posts an empty onboarding. The
  server marks the user onboarded and they get the popular / cold-start feed. The 3-topic
  minimum is enforced only in the app (the PRD makes setup skippable, see task 13).
- **Picker:** `@react-native-documents/picker`, because `react-native-document-picker`
  (named in the task) is deprecated in favour of it. Import mode gives a `file://` URI on
  iOS and a `content://` URI on Android, and RN's `FormData` uploads both directly, so no
  local copy is needed. OPML has no registered MIME type or UTType on most devices, so any
  file can be picked; the app checks the extension and the server checks the content.
- **Visible Back buttons:** stack headers are hidden for a clean full-screen look, so steps
  2–3 show an explicit large Back button rather than relying on swipe-back or the Android
  back key.
- **Accessibility:** topic cards are checkboxes with a checked state. The progress bar is a
  `progressbar` with "Step n of 3". In the family-mode row the `Switch` is the accessible
  control, and the surrounding pressable is just a larger tap target. An earlier version
  hid the switch from screen readers; that was fixed.
- **Emoji for icons**, so no icon font or native asset pipeline is needed yet. They're
  marked unimportant for accessibility.
- **The import result** (`subscription_import`: matched / unmatched feeds) isn't shown,
  because the app switches to the main tabs right away. Showing "Found 12 of 15 shows" is a
  possible follow-up (e.g. in Settings, task 23).
- **Test setup:** the picker (a TurboModule) is mocked globally in `jest.setup.js`.
  `global.FormData` is set to React Native's implementation (with a lint suppression for the
  deep import), so tests see the same file parts as the device. Node's `FormData` would turn
  the file object into the string `"[object Object]"`.
