# Task 9: Audio transcoding, loudness normalization and upload

**Status:** done · **Depends on:** 8

## What was built

`services/ingest/src/podtok_ingest/publish/`:

| Module | What |
| --- | --- |
| `publish/transcode.py` | `measure` (EBU R128 loudness and true peak), `render` (cut, gain, limiter, Opus), `transcode_segment` (measure → render → verify, up to 3 passes) |
| `publish/worker.py` | Claims approved segments without audio, downloads each episode once per batch, publishes to `segments/{segment_id}.opus` |

- **CLI:** `podtok-ingest publish [--limit 20] [--loop]`, or `make publish`.
- **Schema** (migration `23f8cd2bd6e1`):
  - new enum `audio_status`;
  - `segments.audio_status`, `audio_attempts`, `audio_error`, `audio_started_at`
    (indexed);
  - `segments.audio_loudness_lufs`: the published file's loudness. `loudness_lufs` stays
    the source's, from enrichment.
- **Settings:** `SEGMENT_AUDIO_BITRATE` (default 48000).
- **Storage:** uses `storage.S3Store` from task 8 (`Cache-Control: immutable`,
  `audio/ogg; codecs=opus`, with duration and loudness in the object metadata).

## How a segment is processed

1. **Measure:** decode the segment's range from the episode file (seek, then cut exactly
   with `atrim`), downmix to 48 kHz mono, and run FFmpeg's `ebur128` filter (integrated
   loudness, true peak).
2. **Render:** the same range through `volume` (gain = −16 − measured, at most +40 dB),
   then `alimiter` (ceiling −2 dBFS, 5 ms attack, `level=0` so it doesn't re-normalize).
   Encode libopus at 48 kbps, constrained VBR, Ogg container.
3. **Verify:** measure the encoded file. Render again (at most 3 passes in all) if:
   - **the true peak is over −1.5 dBTP:** Opus overshoots the limiter on noisy audio, so
     lower the ceiling by the overshoot (down to −6 dBFS);
   - **otherwise, loudness is off by more than 0.5 LU:** correct the gain by the
     difference.
4. **Upload and store:** `audio_url` and `audio_loudness_lufs`. Temp files are removed with
   the batch's temp directory.

## Verification

- **14 new tests** (351 Python tests pass in total).
  - **Transcoding (9):**
    - −16 ± 1 LUFS, true peak ≤ −1.3 dBTP, exact duration, Ogg Opus 48 kHz mono and
      bitrate, for three sources: a very quiet mono WAV (about −55 LUFS), a loud clipped
      stereo WAV, and a normal MP3;
    - Opus overshoot on noise bursts is brought under the ceiling by re-rendering;
    - only the segment's range is measured (quiet and loud halves of one file both reach
      −16);
    - 32 kbps; a decode round trip;
    - errors: silence, a range past the end, junk.
  - **Worker (5, real Postgres, audio over mocked HTTP):**
    - every field is stored and the stored file re-measures to the stored loudness;
    - one download per episode; less than 0.5× real time;
    - claim filtering;
    - 404 fails and 503 retries;
    - junk, silent and out-of-range audio fail at once;
    - storage errors retry 3 times;
    - 10 segments across 5 episodes.
- **Real run:**
  - **Setup:** 10 approved segments (30–90 s) in the dev database, from 2-minute Piper
    speech files served over HTTP:
    - quiet mono WAV, −50 LUFS;
    - loud, clipped stereo MP3, −9.4 LUFS with a +3.5 dBTP true peak;
    - normal mono MP3, −23 LUFS.
  - **Command:** `podtok-ingest publish`, uploading to SeaweedFS.
  - **Every file was fetched from its public URL and re-measured:**
    - 200, `audio/ogg; codecs=opus`, immutable caching;
    - −16.28 to −16.43 LUFS;
    - true peak −1.56 to −3.02 dBTP;
    - 348–359 KB/min (the spec targets ~360);
    - one pass each;
    - **0.046× real time** (the target is < 0.5×; about 2.8 s per minute of audio,
      including the upload).
  - **Durations are exact,** except that a segment starting at 0:00 of an MP3 is 25 ms short:
    the decoder drops the MP3's encoder delay. Harmless.
  - The test rows and the 10 uploaded files were removed afterwards.
- **Not done:**
  - **Playback in a browser or on a phone.** Ogg Opus plays in Chrome, Firefox, Edge,
    Android, and Safari / iOS 17+. Task 21 is the real check. If the player needs it,
    switch the container in `render()` (for example, Opus in CAF for older iOS, or AAC).
  - **Real podcast files.** No real episodes have been processed yet (task 11).

## Decisions

- **PyAV filters instead of the ffmpeg command line.** This machine has no ffmpeg (same as
  tasks 4 and 6), and PyAV's wheel bundles the filters needed (`ebur128`, `alimiter`,
  `loudnorm`, `atrim`).
- **Measured gain plus a limiter, not one-pass `loudnorm` as the spec wrote.**
  - One-pass `loudnorm` is dynamic: it rides the gain through the file and lands near the
    target. A single linear gain keeps the speech's dynamics and hits the target exactly.
    Re-measuring the encoded file is the same check the spec's test step asks for, done on
    every file.
  - It needs an extra decode pass per segment, which costs little (0.046× real time in
    all).
- **The peak ceiling comes first; loudness is best effort.**
  - On very peaky or noisy audio, holding −1.5 dBTP can leave the file 1–2 LU under
    target. It is still published: the segment is approved, and being slightly quiet is
    better than clipping or missing from the feed.
  - The worker logs these, the CLI counts them as "off the loudness target", and
    `audio_loudness_lufs` records the actual value.
  - Only silent, undecodable or out-of-range audio fails.
- **Gain is capped at +40 dB.** −50 LUFS speech, very quiet but real, needs about +34 dB.
  Above +40 dB the "speech" is almost certainly noise.
- **Constrained VBR:** file size stays close to the nominal bitrate (predictable storage and
  data use; never much above 48 kbps), and pauses still cost less.
- **Mono 48 kHz:** speech podcasts gain nothing from stereo in a car, and it halves the
  data.
- **Object key `segments/{segment_id}.opus`, as the spec says.** A segment's range never
  changes (re-segmenting creates new ids), so the key is stable and can be cached as
  immutable. If the encoding settings ever change for existing segments, write to a new key
  (for example with a version suffix) rather than overwriting, because CDN caches won't
  refresh.
- **"CDN":** `S3_PUBLIC_BASE_URL` decides the URL stored in `audio_url`. Point it at a CDN
  in front of the bucket in production; the worker doesn't need to change.
