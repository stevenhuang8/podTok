# Task 21: Mobile feed player

**Status:** done (code and tests; not yet run on a device) · **Depends on:** 15, 17, 20

## ⚠️ Check first on a device: iOS probably can't play the segment audio

Segment and intro audio is **Ogg Opus** (task 9: `segments/{id}.opus`, `audio/ogg`).
react-native-track-player uses AVPlayer on iOS, and AVFoundation does not read the Ogg
container (iOS 17's Opus support is for CAF/MP4 and Safari's web stack, not AVPlayer).
Android's ExoPlayer plays Ogg Opus.

If the first iOS run confirms it, change the container in task 9's `render()`: **Opus in
CAF** (AVPlayer plays it on iOS 11+, same codec and bitrate) or **AAC in M4A** (universal,
a bit larger). Intros (task 8) are encoded the same way and need the same change. The app
needs no change for either: the cache keeps the file extension.

## What was built

The "Now playing" tab plays the drive feed: each segment's spoken intro, then the segment.

| Where | What |
| --- | --- |
| `src/player/PlayerController.ts` | All player logic: queue, intro → segment, controls, events, keep-going. Plain TypeScript over an `AudioEngine` interface; commands are serialized |
| `src/player/engine.ts` | `AudioEngine` interface and `TrackPlayerEngine` (react-native-track-player v4, one track at a time); `playbackService` |
| `src/player/eventQueue.ts` | `EventQueue`: events in AsyncStorage, uploaded every 30 s, on backgrounding, and on drive end |
| `src/player/audioCache.ts` | `FsAudioCache`: downloads the next 3 segments' intro + audio to the caches directory |
| `src/player/PlayerContext.tsx` | `PlayerProvider` (wraps the main tabs), `usePlayer`, `usePlayerState` |
| `src/screens/main/FeedScreen.tsx` | The screen: start drive, artwork/titles/progress, back / play-pause / skip, the four feedback buttons, keep going, end drive |
| `src/api/drive.ts` | `startSession`, `endSession`, `postEvents`, `continueEpisode`, `saveToLibrary` |
| `index.js` | registers the playback service |
| Server: `FeedSegment` | gains `start_ms` / `end_ms` (where the segment sits in its episode), needed for keep-going and library saves |
| New dependency | `@dr.pogodin/react-native-fs` (maintained fork of react-native-fs) for the audio cache |

### Behaviour

- **Start drive:** `POST /sessions`, `drive_start`, `GET /feed?limit=10`, play the first
  intro. The session ends (`PATCH`, `drive_end`, event flush) on **End drive** or sign-out.
- **Per segment:** `shown` when it starts; intro plays, then `intro_heard`, then the
  segment. A broken intro is skipped straight to the segment; a broken segment moves on.
- **`play`** every 10 s of actual listening, with `position_ms` and a running
  `seconds_played` (what analytics reads; seeks and stalls don't count as listening).
- **`complete`** when the segment ends and ≥ 90 % of it was heard; then auto-advance.
- **Skip:** `skip` with position and seconds played, next segment. **Two skips within
  1.5 s** = `not_for_me` for the skipped segment (and no second skip).
- **Back:** rewinds 15 s (`rewind` event); within the first 3 s (or during an intro) goes
  to the previous segment. Steering-wheel / lock-screen next and previous map to skip and
  back.
- **Not for me:** `not_for_me` + skip. **More like this:** event, keeps playing.
- **Save:** `save` event + `POST /library` with the episode position
  (`start_ms` + position in the segment).
- **What is this?:** replays the intro, then resumes the segment where it was.
- **Keep going:** offered in a segment's last 30 s and for 15 s after it ends. Logs
  `keep_going`, calls `GET /episodes/{id}/continue?from_ms=` (from the current spot, or
  the segment's end), and plays the full episode. Its end, or skip, returns to the feed
  (to the segment that had just started, if any).
- **Queue:** refills from `/feed` when fewer than 3 are waiting, sending every id
  received this drive as `exclude` (capped at 200); duplicates are dropped. Prefetches
  intro + audio of the next 3 segments; cached files play from disk, others stream.
- **Events offline:** kept in AsyncStorage (up to 2,000) until uploaded in batches of 100.
  A 400/422 batch is dropped (can't succeed); anything else is retried later. Event ids
  are UUIDs, so re-sending after a crash is harmless (the server dedupes).

## Decisions

- **The logic is a plain class, not hooks.** Track-player events, timers and network
  calls all feed into one state machine; as a class over an `AudioEngine` interface it is
  tested completely with a fake engine (22 tests), no native audio needed.
- **One track at a time** (`TrackPlayer.load`), not track-player's queue. Intros, segment
  bodies, replays and full episodes interleave and depend on events (keep-going, skips,
  re-ranking in task 22), which is simpler to drive from JS than to keep a native queue
  in sync. Cost: a short gap between intro and segment; cached files keep it small.
- **Remote commands are handled in the app's JS context** (`onRemote`), and the playback
  service is empty. Background audio keeps the JS context alive, so steering-wheel buttons
  work while the phone is locked. If a device test shows otherwise (e.g. Android killing
  the activity), move remote handling into `playbackService`.
- **"Minimal while moving":** v1 assumes the car is always moving, as the task allows
  (`vehicle_moving: true` on every event). The screen keeps the three large transport
  buttons up top; the feedback buttons are below at the 56 pt minimum. A parked/full mode
  needs motion detection (later, with CarPlay/Android Auto).
- **Double-press not-for-me** cancels if back was pressed in between (found by a test: a
  skip right after going back was misread as a double press).
- **Keep-going after the segment ends** (15 s grace) is for the segment that ended, not
  the next one that has started; the started one is put back at the front of the queue.
- **Audio cache:** files are named by a hash of the URL (extension kept), written to
  `.part` and renamed when complete, at most 40 files (oldest deleted); the OS may also
  clear the caches directory. Prefetch failures are silent; playback streams instead.
- **Android:** track-player's own manifest declares the `mediaPlayback` foreground service
  and its permissions. Media-session notifications don't need `POST_NOTIFICATIONS`.
  iOS `UIBackgroundModes: audio` was set in task 19.
- **Lint:** the RN ESLint config forbids `void` and bitwise operators; fire-and-forget
  calls are plain calls, and the hash/UUID code disables `no-bitwise` locally.

## Verification

- **`npm run check` passes:** tsc, ESLint, 44 Jest tests.
  - `PlayerController` (22): intro → segment; prefetch and cached playback; `play` every
    10 s and `complete`; seeking through isn't complete; skip (and during the intro);
    double-press not-for-me; back (rewind, previous, forward again); not for me; more like
    this; save (episode position); what-is-this resume; keep going near the end and after
    the end, and expiry; refill with exclude; duplicates; broken intro / segment / empty
    feed; failed start; pause/play and remote commands; end drive.
  - `EventQueue` (5): ids and timestamps, batches of 100, survives restart, offline vs
    rejected batches, concurrent flushes, cache file names.
  - `FeedScreen` (3): the real API functions and event queue over the faked HTTP
    transport: start, intro, segment, save, skip, end drive, with the exact events posted;
    a failed start; time formatting.
  - The App test now lands on the player's start screen.
- **Python:** `GET /feed` returns `start_ms`/`end_ms`; full suite 423 passed.
- **Not verified:** anything on a device (no Xcode / Android SDK here): actual audio,
  background playback, lock screen and steering-wheel buttons, downloads, offline play,
  and the iOS Ogg question above.
