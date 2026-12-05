# Task 23: Mobile library and settings

**Status:** done (not run on a device) · **Depends on:** 18, 21

## What was built

### Library tab (`src/screens/main/LibraryScreen.tsx`)

- `GET /library` list: artwork, title, show, time left, and a progress bar once started.
  Reloads every time the tab is focused (positions change while listening; saves happen in
  the player) and on pull-to-refresh. An empty library explains how to save.
- **Tap:** resumes the episode in the player from `position_ms` and switches to Now
  playing, which shows "From your library". A finished episode (within 5 s of the end)
  starts over.
- **Swipe left** reveals Remove (`DELETE /library/{id}`). The row is removed immediately and
  put back in its place if the request fails. Screen readers get the same as a "Remove"
  accessibility action (`components/SwipeToDelete.tsx`, core RN `PanResponder`).

### Library playback (`PlayerController.playFromLibrary`)

- The position is saved (`PATCH /library/{id}`) every 15 s while playing, on pause, on
  skip/stop, at the end (as the full duration), when a drive starts and when the drive or
  app session ends.
- Back rewinds 15 s; skip (or the "Stop" / "Back to the drive" button) stops the episode.
- No playback events are logged for library listening (they are per segment).
- **During a drive** the interrupted segment goes back to the front of the queue, and the
  drive resumes with it (from its intro) when the episode ends or is stopped.

### Settings tab (`src/screens/main/SettingsScreen.tsx`)

- **Family mode:** switch → `PATCH /me` (new endpoint); the cached user is updated. On
  failure the switch stays as it was and the error is shown.
- **Interests:** the chosen topics (`GET /onboarding`) as the onboarding topic grid
  (`components/TopicCard.tsx`, now shared). Save → `POST /onboarding` with the topics and
  the current family mode, no file.
- **Account:** email, sign-in provider, **Sign out**, which first ends the drive and uploads
  queued events (while the token is still valid), then clears the token and cached user.
- **About:** app version (from `package.json`), privacy policy and terms links
  (`config.ts`; **placeholder `.invalid` URLs** until there is a site).
- **Debug (`__DEV__` builds only):** events waiting to upload and "Upload now", the last 20
  events logged, clear the audio cache, show onboarding again (local only).

## Server changes

- **`PATCH /me`** `{family_mode}` (only the fields sent change; unknown fields → 422). The
  task names `PATCH /users/{id}`, but every other account route is `/me`, and there's then
  no id to check against the token.
- **Bug fix: re-posting `/onboarding` from Settings dropped subscription interests.** It
  deleted every onboarding-source interest, including the 0.5-weight topics from imported
  OPML subscriptions, and only re-added those when a file was uploaded again. It now
  derives subscription topics from all of the user's `user_subscriptions`, so they survive,
  and a topic unchecked in Settings falls back to 0.5 if a subscription still implies it.
- **Family mode and interest changes clear the user's cached feeds** (the 60 s feed cache
  from task 17). Turning family mode on must apply to the next feed, not up to a minute
  later. `feed_cache.invalidate_user_feeds` finds the sessions with a feed request in the
  last 65 s in `feed_requests`; only those can have cache entries.

## Decisions

- **Events are now stored per user** (`podtok.events.v1.<user id>`). Before, one listener's
  unsent events (say, offline at sign-out) would have been uploaded with the next listener's
  token on the same phone. `PlayerProvider` takes the user id from the navigator.
- **Swipe-to-delete without react-native-gesture-handler.** That library's maintained
  swipeable needs Reanimated too: two native modules for one gesture. A `PanResponder` row
  is about 60 lines; horizontal drags only, so the list still scrolls.
- **Interests need no minimum in Settings.** Onboarding asks for 3, but the server accepts
  any number, and zero means "a mix of everything".
- **"Reset onboarding" is local:** it marks the cached user not onboarded, which shows the
  onboarding flow; finishing it posts the choices again. There's no server reset.
- **"Clear AsyncStorage" on sign out** is the token and cached user (as before) plus the
  player's events once uploaded. The audio cache is left (it's not personal and the OS
  clears it).

## Verification

- **Mobile `npm run check`:** tsc, ESLint, 75 Jest tests (20 new):
  - library playback in the controller (6): resume position, saves every 15 s / on pause /
    at the end, finished episodes restart, back and stop, resuming the drive after,
    `endDrive` and `startDrive` save first;
  - Library screen (7): list with progress and time left, empty state, tap resumes in the
    player via the real track-player engine (mocked native module: `load`, `seekTo(600)`),
    remove by accessibility action and by button, a failed removal goes back in place,
    pull to refresh, retry after a load error;
  - Settings (6): family mode on (PATCH body, cached user) and a failed change, interests
    load/toggle/save (multipart fields, family mode unchanged, no file), sign out uploads
    events with the old token before clearing it, About version and link, debug reset
    onboarding;
  - per-user event storage (1).
- **Python:** 430 passed (7 new: `PATCH /me` ×4, interests kept after a re-post, feed cache
  dropped on family mode and on interest changes).
- **Not verified on a device:** the swipe gesture feel, pull to refresh, opening links,
  library playback with real audio.
