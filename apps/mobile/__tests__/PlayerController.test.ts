import {
  BACK_TO_PREVIOUS_MS,
  DOUBLE_PRESS_MS,
  MIN_QUEUE,
  REWIND_MS,
} from '../src/player/PlayerController';
import { makePlayer, segment, settle } from '../test-utils/fakePlayer';

/** The file name being played, whether streamed or from the cache. */
const fileOf = (url?: string) => url?.split('/').pop();

const batch = (n: number) => Array.from({ length: n }, () => segment());

/** Play the current intro to its end, so the segment body is loaded. */
async function finishIntro(p: ReturnType<typeof makePlayer>) {
  p.engine.end();
  await settle();
}

/** Listen for `seconds` of the segment, one tick per second. */
async function listen(p: ReturnType<typeof makePlayer>, seconds: number) {
  for (let i = 0; i < seconds; i++) {
    p.engine.positionMs += 1000;
    await p.player.tick();
  }
}

describe('PlayerController', () => {
  test('a drive starts a session, plays the intro and then the segment', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();

    const state = p.player.getState();
    expect(state).toMatchObject({
      status: 'playing',
      sessionId: 'session-1',
      phase: 'intro',
      current: segs[0],
      upcoming: 9,
    });
    expect(p.feeds[0]).toEqual({ exclude: [], limit: 10 });
    expect(p.engine.current?.url).toBe(segs[0].intro_audio_url);
    expect(p.events.types()).toEqual(['drive_start', 'shown']);
    expect(p.events.of('shown')[0]).toMatchObject({
      session_id: 'session-1',
      segment_id: segs[0].id,
    });

    await finishIntro(p);
    expect(p.player.getState().phase).toBe('segment');
    expect(fileOf(p.engine.current?.url)).toBe(fileOf(segs[0].audio_url));
    expect(p.events.types()).toEqual(['drive_start', 'shown', 'intro_heard']);
  });

  test('upcoming audio is prefetched, and cached files are played locally', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await settle();
    const urls = p.cache.prefetched.flat();
    expect(urls).toContain(segs[0].audio_url);
    for (const s of segs.slice(1, 4)) {
      expect(urls).toEqual(
        expect.arrayContaining([s.intro_audio_url, s.audio_url]),
      );
    }
    expect(urls).not.toContain(segs[4].audio_url);

    await finishIntro(p);
    expect(p.engine.current?.url).toBe(
      `file:///cache/${fileOf(segs[0].audio_url)}`,
    );
  });

  test('a play event every 10 s of listening, and complete at the end', async () => {
    const [s] = batch(1);
    const p = makePlayer([[{ ...s, duration_ms: 25_000 }]]);
    await p.player.startDrive();
    await finishIntro(p);
    await listen(p, 25);

    const plays = p.events.of('play');
    expect(plays.map(e => e.seconds_played)).toEqual([10, 20]);
    expect(plays[0]).toMatchObject({
      position_ms: 10_000,
      vehicle_moving: true,
    });

    p.engine.end();
    await settle();
    expect(p.events.of('complete')).toHaveLength(1);
    expect(p.events.of('complete')[0]).toMatchObject({
      segment_id: s.id,
      seconds_played: 25,
    });
  });

  test('a segment seeked through is not complete', async () => {
    const segs = batch(3).map(s => ({ ...s, duration_ms: 60_000 }));
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    await listen(p, 5);
    p.engine.positionMs = 59_000; // a jump: doesn't count as listening
    await p.player.tick();
    p.engine.end();
    await settle();
    expect(p.events.of('complete')).toHaveLength(0);
    expect(p.player.getState().current).toEqual(segs[1]); // auto-advanced
  });

  test('skip logs where and how long, then plays the next intro', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    await listen(p, 12);
    await p.player.skip();

    expect(p.events.of('skip')[0]).toMatchObject({
      segment_id: segs[0].id,
      position_ms: 12_000,
      seconds_played: 12,
    });
    const state = p.player.getState();
    expect(state.current).toEqual(segs[1]);
    expect(state.phase).toBe('intro');
    expect(p.events.of('shown').map(e => e.segment_id)).toEqual([
      segs[0].id,
      segs[1].id,
    ]);
  });

  test('a skip during the intro reports position 0', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    p.engine.positionMs = 2_000;
    await p.player.skip();
    expect(p.events.of('skip')[0]).toMatchObject({
      position_ms: 0,
      seconds_played: 0,
    });
  });

  test('double-pressing skip marks the skipped segment not-for-me', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await p.player.skip();
    p.clock.t += DOUBLE_PRESS_MS - 100;
    await p.player.skip();

    expect(p.events.of('not_for_me')).toHaveLength(1);
    expect(p.events.of('not_for_me')[0]).toMatchObject({
      segment_id: segs[0].id,
      metadata: { via: 'double_skip' },
    });
    expect(p.events.of('skip')).toHaveLength(1);
    expect(p.player.getState().current).toEqual(segs[1]); // not skipped again

    p.clock.t += DOUBLE_PRESS_MS + 100; // a later skip is a normal skip
    await p.player.skip();
    expect(p.events.of('skip')).toHaveLength(2);
    expect(p.player.getState().current).toEqual(segs[2]);
  });

  test('back rewinds 15 s, and near the start goes to the previous segment', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    p.engine.positionMs = 40_000;
    await p.player.back();
    expect(p.engine.positionMs).toBe(40_000 - REWIND_MS);
    expect(p.events.of('rewind')[0]).toMatchObject({ position_ms: 40_000 });

    await p.player.skip();
    p.engine.positionMs = BACK_TO_PREVIOUS_MS - 1_000;
    await p.player.back();
    const state = p.player.getState();
    expect(state.current).toEqual(segs[0]);
    expect(state.phase).toBe('intro');

    // And skipping forward again returns to the segment we went back from.
    await p.player.skip();
    expect(p.player.getState().current).toEqual(segs[1]);
  });

  test('not for me logs and skips', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    await listen(p, 3);
    await p.player.notForMe();
    expect(p.events.of('not_for_me')[0]).toMatchObject({
      segment_id: segs[0].id,
      position_ms: 3_000,
      seconds_played: 3,
    });
    expect(p.player.getState().current).toEqual(segs[1]);
  });

  test('more like this logs and keeps playing', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    await p.player.moreLikeThis();
    expect(p.events.of('more_like_this')).toHaveLength(1);
    expect(p.player.getState()).toMatchObject({
      current: segs[0],
      phase: 'segment',
      notice: 'More like this — noted',
    });
  });

  test('save logs and adds the episode to the library at the current spot', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    p.engine.positionMs = 30_000;
    await p.player.save();
    expect(p.saves).toEqual([[segs[0].episode_id, segs[0].start_ms + 30_000]]);
    expect(p.events.of('save')[0]).toMatchObject({
      segment_id: segs[0].id,
      metadata: {
        episode_id: segs[0].episode_id,
        episode_position_ms: segs[0].start_ms + 30_000,
      },
    });
    expect(p.player.getState().saved).toBe(true);
  });

  test('what is this replays the intro, then resumes the segment', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    p.engine.positionMs = 45_000;
    await p.player.whatIsThis();
    expect(p.player.getState().phase).toBe('replay');
    expect(p.engine.current?.url).toBe(segs[0].intro_audio_url);
    expect(p.events.of('shown')).toHaveLength(1); // not "shown" again

    p.engine.end();
    await settle();
    expect(p.player.getState().phase).toBe('segment');
    const last = p.engine.loads[p.engine.loads.length - 1];
    expect(fileOf(last.track.url)).toBe(fileOf(segs[0].audio_url));
    expect(last.startMs).toBe(45_000);
    expect(p.events.of('intro_heard')).toHaveLength(1); // only the first time
  });

  test('keep going near the end plays the rest of the episode, then back to the feed', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    p.engine.durationMs = segs[0].duration_ms;
    p.engine.positionMs = segs[0].duration_ms - 20_000;
    await p.player.tick();
    expect(p.player.getState().canKeepGoing).toBe(true);

    await p.player.keepGoing();
    const from = segs[0].start_ms + segs[0].duration_ms - 20_000;
    expect(p.continues).toEqual([[segs[0].episode_id, from]]);
    expect(p.events.of('keep_going')[0]).toMatchObject({
      segment_id: segs[0].id,
    });
    expect(p.engine.loads[p.engine.loads.length - 1]).toMatchObject({
      track: { url: 'https://cdn.test/full.mp3' },
      startMs: from,
    });
    expect(p.player.getState()).toMatchObject({
      phase: 'episode',
      canKeepGoing: false,
    });

    p.engine.end();
    await settle();
    expect(p.player.getState()).toMatchObject({
      current: segs[1],
      phase: 'intro',
    });
  });

  test('keep going is offered just after a segment ends, for the segment that ended', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    p.engine.end(); // segment ends; the next intro starts
    await settle();
    await p.player.tick();
    expect(p.player.getState()).toMatchObject({
      current: segs[1],
      canKeepGoing: true,
    });

    await p.player.keepGoing();
    expect(p.continues).toEqual([[segs[0].episode_id, segs[0].end_ms]]);
    expect(p.player.getState()).toMatchObject({
      current: segs[0],
      phase: 'episode',
    });

    await p.player.skip(); // leaving the episode returns to the segment that was cut off
    expect(p.player.getState().current).toEqual(segs[1]);
  });

  test('keep going expires', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    p.engine.end();
    await settle();
    p.clock.t += 16_000;
    await p.player.tick();
    expect(p.player.getState().canKeepGoing).toBe(false);
  });

  test('the queue is refilled when low, excluding segments already received', async () => {
    const first = batch(MIN_QUEUE + 1);
    const second = batch(10);
    const p = makePlayer([first, second]);
    await p.player.startDrive(); // 3 left
    await p.player.skip(); // 2 left: refill
    await settle();
    expect(p.feeds).toHaveLength(2);
    expect(new Set(p.feeds[1].exclude)).toEqual(new Set(first.map(s => s.id)));
    expect(p.player.getState().upcoming).toBe(2 + 10);
  });

  test('segments the feed returns twice are not queued twice', async () => {
    const segs = batch(2);
    const p = makePlayer([segs, [segs[1], ...batch(1)]]);
    await p.player.startDrive();
    await settle();
    expect(p.player.getState().upcoming).toBe(2);
  });

  test('an empty feed ends in out_of_segments; a broken intro is skipped', async () => {
    const [only] = batch(1);
    const p = makePlayer([[only]]);
    await p.player.startDrive();
    p.engine.fail();
    await settle();
    expect(p.player.getState().phase).toBe('segment');
    expect(fileOf(p.engine.current?.url)).toBe(fileOf(only.audio_url));

    p.engine.fail(); // the segment itself won't play
    await settle();
    expect(p.player.getState()).toMatchObject({
      status: 'out_of_segments',
      current: null,
    });
  });

  test('if the session cannot be started the drive shows an error', async () => {
    const p = makePlayer([]);
    p.api.startSession = async () => {
      throw new Error('offline');
    };
    await p.player.startDrive();
    expect(p.player.getState().status).toBe('error');
    expect(p.events.logged).toHaveLength(0);
  });

  test('pause and play, including from the lock screen and steering wheel', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await p.player.togglePlay();
    expect(p.player.getState().status).toBe('paused');
    expect(p.engine.playing).toBe(false);
    p.engine.remote('play');
    await settle();
    expect(p.player.getState().status).toBe('playing');
    p.engine.remote('next');
    await settle();
    expect(p.player.getState().current).toEqual(segs[1]);
    p.engine.remote('previous');
    await settle();
    expect(p.player.getState().current).toEqual(segs[0]);
  });

  test('ending the drive logs drive_end, flushes events and closes the session', async () => {
    const p = makePlayer([batch(10)]);
    await p.player.startDrive();
    await p.player.endDrive();
    expect(p.events.types()[p.events.types().length - 1]).toBe('drive_end');
    expect(p.events.flushes).toBe(1);
    expect(p.ended).toEqual(['session-1']);
    expect(p.player.getState()).toMatchObject({
      status: 'idle',
      current: null,
    });
    p.engine.end(); // listeners were removed
    await settle();
    expect(p.player.getState().status).toBe('idle');
  });
});

describe('library playback', () => {
  const saved = {
    episode_id: 'ep-saved',
    title: 'A saved episode',
    show_id: 'show-saved',
    show_title: 'Saved Show',
    artwork_url: null,
    audio_url: 'https://cdn.test/saved.mp3',
    duration_ms: 3_000_000,
    position_ms: 1_200_000,
    saved_at: new Date(0).toISOString(),
  };

  test('plays from the saved position, saving it every 15 s, on pause and at the end', async () => {
    const p = makePlayer([]);
    await p.player.playFromLibrary(saved);
    expect(p.engine.loads[0]).toMatchObject({
      track: { url: saved.audio_url, title: saved.title, artist: 'Saved Show' },
      startMs: saved.position_ms,
    });
    expect(p.player.getState()).toMatchObject({
      status: 'playing',
      phase: 'episode',
      library: saved,
      current: null,
      sessionId: null,
    });
    expect(p.events.logged).toHaveLength(0); // no drive, no events

    p.engine.positionMs += 5_000;
    p.clock.t += 5_000;
    await p.player.tick();
    expect(p.positions).toEqual([]);
    p.engine.positionMs += 10_000;
    p.clock.t += 10_000;
    await p.player.tick();
    expect(p.positions).toEqual([['ep-saved', saved.position_ms + 15_000]]);

    await p.player.togglePlay(); // pause saves
    expect(p.positions).toHaveLength(2);
    await p.player.togglePlay();

    p.engine.end();
    await settle();
    expect(p.positions[p.positions.length - 1]).toEqual([
      'ep-saved',
      saved.duration_ms,
    ]);
    expect(p.player.getState()).toMatchObject({ status: 'idle', library: null });
  });

  test('a finished episode starts over', async () => {
    const p = makePlayer([]);
    await p.player.playFromLibrary({ ...saved, position_ms: saved.duration_ms });
    expect(p.engine.loads[0].startMs).toBe(0);
  });

  test('back rewinds 15 s; skip stops and saves', async () => {
    const p = makePlayer([]);
    await p.player.playFromLibrary(saved);
    await p.player.back();
    expect(p.engine.positionMs).toBe(saved.position_ms - 15_000);
    await p.player.skip();
    expect(p.positions).toEqual([['ep-saved', saved.position_ms - 15_000]]);
    expect(p.player.getState().status).toBe('idle');
    p.engine.end(); // listeners removed with no drive
    await settle();
    expect(p.positions).toHaveLength(1);
  });

  test('during a drive, the drive resumes with the interrupted segment', async () => {
    const segs = batch(10);
    const p = makePlayer([segs]);
    await p.player.startDrive();
    await finishIntro(p);
    await p.player.playFromLibrary(saved);
    expect(p.player.getState()).toMatchObject({
      sessionId: 'session-1',
      library: saved,
      current: null,
    });

    p.engine.end();
    await settle();
    expect(p.player.getState()).toMatchObject({
      current: segs[0],
      phase: 'intro',
      library: null,
    });
    expect(p.events.of('shown').map(e => e.segment_id)).toEqual([
      segs[0].id,
      segs[0].id,
    ]);
  });

  test('ending the drive saves the library position', async () => {
    const p = makePlayer([batch(10)]);
    await p.player.startDrive();
    await p.player.playFromLibrary(saved);
    p.engine.positionMs = 1_500_000;
    await p.player.endDrive();
    expect(p.positions).toEqual([['ep-saved', 1_500_000]]);
    expect(p.player.getState().status).toBe('idle');
  });

  test('starting a drive while an episode plays saves it first', async () => {
    const p = makePlayer([batch(10)]);
    await p.player.playFromLibrary(saved);
    await p.player.startDrive();
    expect(p.positions).toEqual([['ep-saved', saved.position_ms]]);
    expect(p.player.getState()).toMatchObject({ library: null, phase: 'intro' });
  });
});
