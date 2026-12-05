import type { Feed, FeedSegment } from '../src/api/types';
import type { AudioCache } from '../src/player/audioCache';
import type {
  AudioEngine,
  RemoteCommand,
  TrackInfo,
} from '../src/player/engine';
import type { EventLog, NewEvent } from '../src/player/eventQueue';
import {
  PlayerController,
  type PlayerApi,
} from '../src/player/PlayerController';

/** An audio engine that plays nothing: tests set the position and fire end/error/remote. */
export class FakeEngine implements AudioEngine {
  loads: Array<{ track: TrackInfo; startMs: number }> = [];
  seeks: number[] = [];
  positionMs = 0;
  durationMs = 0;
  playing = false;
  private ended = new Set<() => void>();
  private errors = new Set<(m: string) => void>();
  private remotes = new Set<(c: RemoteCommand) => void>();

  get current(): TrackInfo | undefined {
    return this.loads[this.loads.length - 1]?.track;
  }
  setup = async () => undefined;
  load = async (track: TrackInfo, startMs = 0) => {
    this.loads.push({ track, startMs });
    this.positionMs = startMs;
    this.playing = true;
  };
  play = async () => {
    this.playing = true;
  };
  pause = async () => {
    this.playing = false;
  };
  stop = async () => {
    this.playing = false;
  };
  seekTo = async (ms: number) => {
    this.seeks.push(ms);
    this.positionMs = ms;
  };
  getProgress = async () => ({
    positionMs: this.positionMs,
    durationMs: this.durationMs,
  });
  onEnded(l: () => void) {
    this.ended.add(l);
    return () => this.ended.delete(l);
  }
  onError(l: (m: string) => void) {
    this.errors.add(l);
    return () => this.errors.delete(l);
  }
  onRemote(l: (c: RemoteCommand) => void) {
    this.remotes.add(l);
    return () => this.remotes.delete(l);
  }
  end() {
    this.ended.forEach(l => l());
  }
  fail(message = 'boom') {
    this.errors.forEach(l => l(message));
  }
  remote(command: RemoteCommand) {
    this.remotes.forEach(l => l(command));
  }
}

export class MemoryEvents implements EventLog {
  logged: NewEvent[] = [];
  flushes = 0;
  log(e: NewEvent) {
    this.logged.push(e);
  }
  async flush() {
    this.flushes += 1;
  }
  types() {
    return this.logged.map(e => e.type);
  }
  of(type: NewEvent['type']) {
    return this.logged.filter(e => e.type === type);
  }
}

export class MemoryCache implements AudioCache {
  cached = new Set<string>();
  prefetched: string[][] = [];
  async uriFor(url: string) {
    return this.cached.has(url) ? `file:///cache/${url.split('/').pop()}` : url;
  }
  async prefetch(urls: string[]) {
    this.prefetched.push(urls);
    urls.forEach(u => this.cached.add(u));
  }
  async clear() {
    this.cached.clear();
  }
}

let counter = 0;
export const DIM = 32;

/** A unit vector along `axis`: different axes are orthogonal (similarity 0). */
export function axis(i: number, dim = DIM): number[] {
  const v = new Array(dim).fill(0);
  v[i % dim] = 1;
  return v;
}

/** A unit vector at cosine `similarity` to axis(i), leaning towards axis(j). */
export function near(i: number, similarity: number, j = i + 1): number[] {
  const v = axis(i);
  v[j % DIM] = Math.sqrt(1 - similarity * similarity);
  v[i % DIM] = similarity;
  return v;
}

/** Each segment gets its own direction, so by default no two are similar. */
export function segment(overrides: Partial<FeedSegment> = {}): FeedSegment {
  counter += 1;
  const n = String(counter).padStart(12, '0');
  return {
    id: `00000000-0000-4000-8000-${n}`,
    episode_id: `10000000-0000-4000-8000-${n}`,
    show_id: `20000000-0000-4000-8000-${n}`,
    show_name: `Show ${counter}`,
    artwork_url: null,
    title: `Segment ${counter}`,
    topics: ['science'],
    start_ms: 600_000,
    end_ms: 900_000,
    duration_ms: 300_000,
    audio_url: `https://cdn.test/seg-${counter}.mp3`,
    intro_audio_url: `https://cdn.test/intro-${counter}.mp3`,
    embedding: axis(counter),
    slot: 'ranked',
    ...overrides,
  };
}

export function fakePlayerApi(batches: FeedSegment[][]) {
  const feeds: Array<{ exclude?: string[]; limit?: number }> = [];
  const saves: Array<[string, number]> = [];
  const continues: Array<[string, number]> = [];
  const positions: Array<[string, number]> = [];
  const ended: string[] = [];
  const api: PlayerApi = {
    startSession: async () => ({
      id: 'session-1',
      started_at: new Date(0).toISOString(),
      ended_at: null,
      expected_duration_ms: null,
      route_type: null,
      session_intent_topic: null,
    }),
    endSession: async id => {
      ended.push(id);
    },
    fetchFeed: async ({ sessionId, exclude, limit }): Promise<Feed> => {
      feeds.push({ exclude, limit });
      return { session_id: sessionId, segments: batches.shift() ?? [] };
    },
    continueEpisode: async (episodeId, fromMs) => {
      continues.push([episodeId, fromMs]);
      return {
        episode_id: episodeId,
        title: 'Full episode',
        show_id: 'show',
        show_title: 'The Show',
        artwork_url: null,
        audio_url: 'https://cdn.test/full.mp3',
        duration_ms: 3_600_000,
        start_ms: fromMs,
      };
    },
    saveToLibrary: async (episodeId, positionMs) => {
      saves.push([episodeId, positionMs]);
    },
    updateLibraryPosition: async (episodeId, positionMs) => {
      positions.push([episodeId, positionMs]);
    },
  };
  return { api, feeds, saves, continues, positions, ended };
}

/** A controller over fakes, with a hand-driven clock (`clock.t`) and no timers. */
export function makePlayer(batches: FeedSegment[][]) {
  const engine = new FakeEngine();
  const events = new MemoryEvents();
  const cache = new MemoryCache();
  const remote = fakePlayerApi(batches);
  const clock = { t: 1_000_000 };
  const player = new PlayerController({
    engine,
    events,
    cache,
    api: remote.api,
    now: () => clock.t,
    every: () => () => undefined,
  });
  return { player, engine, events, cache, clock, ...remote };
}

/** Let queued promise chains (the controller's command queue, background refills) run. */
export async function settle() {
  for (let i = 0; i < 10; i++) {
    await new Promise<void>(resolve => setImmediate(resolve));
  }
}
