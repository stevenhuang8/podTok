import type {
  DriveSession,
  EpisodeContinue,
  Feed,
  FeedSegment,
  LibraryItem,
} from '../api/types';
import type { AudioCache } from './audioCache';
import type { AudioEngine, RemoteCommand, TrackInfo } from './engine';
import type { EventLog } from './eventQueue';
import { RECENT_SKIPS, splitSimilar } from './rerank';

/** Refill the queue from GET /feed when fewer than this many segments are waiting. */
export const MIN_QUEUE = 3;
/** Segments (intro + audio) downloaded ahead of the current one. */
export const PREFETCH_AHEAD = 3;
export const FEED_BATCH = 10;
/** A `play` event is logged after every 10 s of listening. */
export const PLAY_EVENT_EVERY_S = 10;
/** Listened to at least this share of a segment: it counts as complete. */
export const COMPLETE_FRACTION = 0.9;
/** While a library episode plays, its position is saved this often (and on pause/stop). */
export const LIBRARY_SAVE_EVERY_MS = 15_000;
/** Back rewinds this far; within the first BACK_TO_PREVIOUS_MS it goes to the previous item. */
export const REWIND_MS = 15_000;
export const BACK_TO_PREVIOUS_MS = 3_000;
/** A second skip this soon after a skip marks the skipped segment "not for me". */
export const DOUBLE_PRESS_MS = 1_500;
/** "Keep going" is offered in a segment's last 30 s and for 15 s after it ends. */
export const KEEP_GOING_BEFORE_END_MS = 30_000;
export const KEEP_GOING_AFTER_END_MS = 15_000;
const HISTORY_LIMIT = 20;
const MAX_EXCLUDE = 200;

export interface PlayerApi {
  startSession(): Promise<DriveSession>;
  endSession(sessionId: string, endedAt: Date): Promise<unknown>;
  fetchFeed(input: {
    sessionId: string;
    exclude?: string[];
    limit?: number;
  }): Promise<Feed>;
  continueEpisode(episodeId: string, fromMs: number): Promise<EpisodeContinue>;
  saveToLibrary(episodeId: string, positionMs: number): Promise<void>;
  updateLibraryPosition(episodeId: string, positionMs: number): Promise<void>;
}

export interface PlayerDeps {
  engine: AudioEngine;
  cache: AudioCache;
  events: EventLog;
  api: PlayerApi;
  now?: () => number;
  /** Calls `fn` every `ms`; returns a canceller. Tests drive `tick()` themselves. */
  every?: (ms: number, fn: () => void) => () => void;
}

/** intro → segment; `replay` is "what is this?" (the intro again, then back to the segment). */
export type Phase = 'intro' | 'segment' | 'replay' | 'episode';

export type PlayerStatus =
  | 'idle' // no drive
  | 'starting'
  | 'playing'
  | 'paused'
  | 'out_of_segments' // the feed is empty for now
  | 'error';

export interface PlayerState {
  status: PlayerStatus;
  sessionId: string | null;
  phase: Phase | null;
  current: FeedSegment | null;
  /** The full episode, after "keep going" or from the library. */
  episode: EpisodeContinue | null;
  /** Set while a saved episode from the library plays (`current` is then null). */
  library: LibraryItem | null;
  positionMs: number;
  durationMs: number;
  upcoming: number;
  /** Show the "keep going" button. */
  canKeepGoing: boolean;
  saved: boolean;
  /** A short confirmation to show, e.g. "Saved to your library". */
  notice: string | null;
  error: string | null;
}

const IDLE: PlayerState = {
  status: 'idle',
  sessionId: null,
  phase: null,
  current: null,
  episode: null,
  library: null,
  positionMs: 0,
  durationMs: 0,
  upcoming: 0,
  canKeepGoing: false,
  saved: false,
  notice: null,
  error: null,
};

/**
 * The drive player: fetches the feed, plays each segment's spoken intro and then the
 * segment, handles the controls, and logs playback events. Pure TypeScript over an
 * `AudioEngine`, so all of it is testable without native audio.
 *
 * Commands are serialized (one finishes before the next starts), so fast repeated presses
 * can't interleave track loads.
 */
export class PlayerController {
  private state: PlayerState = IDLE;
  private readonly listeners = new Set<(s: PlayerState) => void>();
  private chain: Promise<void> = Promise.resolve();
  private cleanups: Array<() => void> = [];
  private lastLibrarySaveAt = 0;
  private stopTicking: (() => void) | null = null;

  /** Upcoming segments, in rank order. */
  private queue: FeedSegment[] = [];
  /**
   * Segments too similar to something skipped this drive (task 22): played only after
   * `queue`, and only once a refill has had a chance to bring better ones.
   */
  private demoted: FeedSegment[] = [];
  private rank = new Map<string, number>(); // arrival order, the feed's ranking
  private recentSkips: number[][] = []; // embeddings of the last few skipped segments
  private history: FeedSegment[] = [];
  private known = new Set<string>(); // every segment id this drive has received
  private refilling: Promise<void> | null = null;

  // Listening bookkeeping for the current segment.
  private secondsPlayed = 0;
  private lastPositionMs = 0;
  private playEventsLogged = 0;
  private resumeMs = 0; // where "what is this?" returns to
  private lastSkip: {
    segment: FeedSegment;
    at: number;
    positionMs: number;
    secondsPlayed: number;
  } | null = null;
  private justEnded: { segment: FeedSegment; until: number } | null = null;

  private readonly now: () => number;
  private readonly every: (ms: number, fn: () => void) => () => void;

  constructor(private readonly deps: PlayerDeps) {
    this.now = deps.now ?? Date.now;
    this.every =
      deps.every ??
      ((ms, fn) => {
        const t = setInterval(fn, ms);
        return () => clearInterval(t);
      });
  }

  // --- state ---------------------------------------------------------------------------

  getState = (): PlayerState => this.state;

  get events(): EventLog {
    return this.deps.events;
  }

  get cache(): AudioCache {
    return this.deps.cache;
  }

  subscribe = (listener: (s: PlayerState) => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  private set(patch: Partial<PlayerState>): void {
    this.state = {
      ...this.state,
      upcoming: this.queue.length + this.demoted.length,
      ...patch,
    };
    this.listeners.forEach(l => l(this.state));
  }

  private run(task: () => Promise<void>): Promise<void> {
    const next = this.chain.then(task).catch(error => {
      this.set({ notice: null, error: String(error?.message ?? error) });
    });
    this.chain = next;
    return next;
  }

  // --- drive lifecycle -----------------------------------------------------------------

  startDrive(): Promise<void> {
    return this.run(async () => {
      if (this.state.sessionId) {
        return;
      }
      await this.saveLibraryPosition();
      this.set({ ...IDLE, status: 'starting' });
      try {
        await this.deps.engine.setup();
        const session = await this.deps.api.startSession();
        this.set({ sessionId: session.id });
      } catch {
        this.set({
          status: 'error',
          error:
            "Couldn't start the drive. Check your connection and try again.",
        });
        return;
      }
      this.deps.events.log({
        type: 'drive_start',
        session_id: this.state.sessionId,
        segment_id: null,
      });
      this.attach();
      await this.advance();
    });
  }

  endDrive(): Promise<void> {
    return this.run(async () => {
      const sessionId = this.state.sessionId;
      if (!sessionId && !this.state.library) {
        return;
      }
      await this.saveLibraryPosition();
      this.detach();
      await this.deps.engine.stop().catch(() => undefined);
      if (!sessionId) {
        this.set({ ...IDLE });
        return;
      }
      this.deps.events.log({
        type: 'drive_end',
        session_id: sessionId,
        segment_id: null,
      });
      this.queue = [];
      this.demoted = [];
      this.rank.clear();
      this.recentSkips = [];
      this.history = [];
      this.known.clear();
      this.set({ ...IDLE });
      await this.deps.events.flush().catch(() => undefined);
      await this.deps.api
        .endSession(sessionId, new Date(this.now()))
        .catch(() => undefined);
    });
  }

  /** Stop listening to the engine (e.g. on sign-out). */
  dispose(): void {
    this.detach();
  }

  private attach(): void {
    if (this.cleanups.length > 0) {
      return; // already listening (a library episode started before the drive)
    }
    const { engine } = this.deps;
    this.cleanups = [
      engine.onEnded(() => this.run(() => this.trackEnded())),
      engine.onError(() => this.run(() => this.trackFailed())),
      engine.onRemote(command => this.remote(command)),
    ];
    this.stopTicking = this.every(1000, () => this.tick());
  }

  private detach(): void {
    this.cleanups.forEach(c => c());
    this.cleanups = [];
    this.stopTicking?.();
    this.stopTicking = null;
  }

  // --- controls --------------------------------------------------------------------------

  togglePlay(): Promise<void> {
    return this.run(async () => {
      if (this.state.status === 'playing') {
        await this.deps.engine.pause();
        this.set({ status: 'paused' });
        await this.saveLibraryPosition();
      } else if (this.state.status === 'paused') {
        await this.deps.engine.play();
        this.set({ status: 'playing' });
      }
    });
  }

  /** Next segment. Pressed twice quickly: the skipped segment is "not for me". */
  skip(): Promise<void> {
    const pressedAt = this.now();
    return this.run(async () => {
      if (this.state.library) {
        await this.leaveLibrary();
        return;
      }
      if (!this.state.current) {
        return;
      }
      const previous = this.lastSkip;
      if (previous && pressedAt - previous.at <= DOUBLE_PRESS_MS) {
        this.lastSkip = null;
        this.logFor(previous.segment, 'not_for_me', {
          position_ms: previous.positionMs,
          seconds_played: previous.secondsPlayed,
          metadata: { via: 'double_skip' },
        });
        this.set({ notice: 'Got it — less like that' });
        return;
      }
      if (this.state.phase === 'episode') {
        await this.advance(); // leave the full episode, back to the feed
        return;
      }
      const positionMs = await this.segmentPositionMs();
      const moved = this.avoidSimilar(this.state.current);
      this.logFor(this.state.current, 'skip', {
        position_ms: positionMs,
        seconds_played: this.roundedSeconds(),
        metadata: { reranked: moved },
      });
      this.lastSkip = {
        segment: this.state.current,
        at: pressedAt,
        positionMs,
        secondsPlayed: this.roundedSeconds(),
      };
      await this.advance();
    });
  }

  /** Rewind 15 s; near the start of an item, go back to the previous one. */
  back(): Promise<void> {
    return this.run(async () => {
      const { phase, current } = this.state;
      if (this.state.library) {
        const { positionMs } = await this.deps.engine.getProgress();
        const to = Math.max(0, positionMs - REWIND_MS);
        await this.deps.engine.seekTo(to);
        this.set({ positionMs: to });
        return;
      }
      if (!current) {
        return;
      }
      this.lastSkip = null; // a skip after going back is a new skip, not a double press
      const { positionMs } = await this.deps.engine.getProgress();
      const inBody = phase === 'segment' || phase === 'episode';
      if (inBody && positionMs > BACK_TO_PREVIOUS_MS) {
        const to = Math.max(0, positionMs - REWIND_MS);
        await this.deps.engine.seekTo(to);
        this.lastPositionMs = to;
        if (phase === 'segment') {
          this.logFor(current, 'rewind', {
            position_ms: Math.round(positionMs),
          });
        }
        this.set({ positionMs: to });
        return;
      }
      const previous = this.history.pop();
      if (!previous) {
        await this.deps.engine.seekTo(0);
        this.lastPositionMs = 0;
        this.set({ positionMs: 0 });
        return;
      }
      this.queue.unshift(current);
      await this.startItem(previous);
    });
  }

  notForMe(): Promise<void> {
    return this.run(async () => {
      const { current, phase } = this.state;
      if (!current) {
        return;
      }
      this.lastSkip = null;
      if (phase !== 'episode') {
        const moved = this.avoidSimilar(current);
        this.logFor(current, 'not_for_me', {
          position_ms: await this.segmentPositionMs(),
          seconds_played: this.roundedSeconds(),
          metadata: { reranked: moved },
        });
      }
      this.set({ notice: 'Got it — less like that' });
      await this.advance();
    });
  }

  moreLikeThis(): Promise<void> {
    return this.run(async () => {
      const { current } = this.state;
      if (!current) {
        return;
      }
      this.logFor(current, 'more_like_this', {
        position_ms: await this.segmentPositionMs(),
        seconds_played: this.roundedSeconds(),
      });
      this.set({ notice: 'More like this — noted' });
    });
  }

  /** Save the current episode to the library, at the current spot in it. */
  save(): Promise<void> {
    return this.run(async () => {
      const { current, phase, episode } = this.state;
      if (!current) {
        return;
      }
      const { positionMs } = await this.deps.engine.getProgress();
      const episodeId = episode?.episode_id ?? current.episode_id;
      const inEpisodeMs =
        phase === 'episode'
          ? positionMs
          : current.start_ms + (phase === 'segment' ? positionMs : 0);
      this.logFor(current, 'save', {
        position_ms: Math.round(phase === 'segment' ? positionMs : 0),
        metadata: {
          episode_id: episodeId,
          episode_position_ms: Math.round(inEpisodeMs),
        },
      });
      try {
        await this.deps.api.saveToLibrary(episodeId, inEpisodeMs);
        this.set({ saved: true, notice: 'Saved to your library' });
      } catch {
        this.set({ notice: "Couldn't save — try again" });
      }
    });
  }

  /** Replay the spoken intro, then carry on where the segment was. */
  whatIsThis(): Promise<void> {
    return this.run(async () => {
      const { current, phase } = this.state;
      if (!current) {
        return;
      }
      if (phase === 'intro' || phase === 'replay') {
        await this.deps.engine.seekTo(0);
        return;
      }
      if (phase !== 'segment') {
        return;
      }
      const { positionMs } = await this.deps.engine.getProgress();
      this.resumeMs = positionMs;
      await this.load('replay', current.intro_audio_url, current);
    });
  }

  /** Play the rest of the episode this segment came from. */
  keepGoing(): Promise<void> {
    return this.run(async () => {
      const target = this.keepGoingTarget();
      const { current, phase } = this.state;
      if (!target || !current) {
        return;
      }
      let fromMs = target.end_ms;
      if (target.id === current.id && phase === 'segment') {
        const { positionMs } = await this.deps.engine.getProgress();
        fromMs = target.start_ms + positionMs; // carry on seamlessly from here
      }
      this.logFor(target, 'keep_going', {
        position_ms: Math.round(fromMs - target.start_ms),
      });
      let episode: EpisodeContinue;
      try {
        episode = await this.deps.api.continueEpisode(
          target.episode_id,
          fromMs,
        );
      } catch {
        this.set({ notice: "Couldn't load the full episode" });
        return;
      }
      if (target.id !== current.id) {
        // The next item had already started: keep it for after the episode.
        this.queue.unshift(current);
        this.history = this.history.filter(s => s.id !== target.id);
      }
      this.justEnded = null;
      this.set({ current: target, episode, saved: false, canKeepGoing: false });
      await this.deps.engine.load(
        {
          url: episode.audio_url,
          title: episode.title,
          artist: episode.show_title,
          artwork: episode.artwork_url,
        },
        episode.start_ms,
      );
      this.lastPositionMs = episode.start_ms;
      this.set({
        phase: 'episode',
        status: 'playing',
        positionMs: episode.start_ms,
        durationMs: episode.duration_ms ?? 0,
      });
    });
  }

  /**
   * Play a saved episode from where the listener left off (Library screen). During a
   * drive, the drive's current segment is put back first in the queue, and the drive
   * carries on when the episode ends or is skipped.
   */
  playFromLibrary(item: LibraryItem): Promise<void> {
    return this.run(async () => {
      await this.saveLibraryPosition(); // another saved episode that was playing
      await this.deps.engine.setup();
      this.attach();
      const { current, phase } = this.state;
      if (current && phase !== 'episode') {
        this.queue.unshift(current); // replay it from its intro after the episode
      }
      this.justEnded = null;
      this.lastSkip = null;
      const nearEnd =
        item.duration_ms !== null && item.position_ms >= item.duration_ms - 5_000;
      const startMs = nearEnd ? 0 : item.position_ms; // finished: start over
      const episode: EpisodeContinue = {
        episode_id: item.episode_id,
        title: item.title,
        show_id: item.show_id,
        show_title: item.show_title,
        artwork_url: item.artwork_url,
        audio_url: item.audio_url,
        duration_ms: item.duration_ms,
        start_ms: startMs,
      };
      this.set({
        current: null,
        episode,
        library: item,
        saved: true,
        canKeepGoing: false,
        notice: null,
        error: null,
      });
      await this.deps.engine.load(
        {
          url: item.audio_url,
          title: item.title,
          artist: item.show_title,
          artwork: item.artwork_url,
        },
        startMs,
      );
      this.lastLibrarySaveAt = this.now();
      this.set({
        phase: 'episode',
        status: 'playing',
        positionMs: startMs,
        durationMs: item.duration_ms ?? 0,
      });
    });
  }

  /** Stop the library episode: back to the drive if there is one, else idle. */
  private async leaveLibrary(positionMs?: number): Promise<void> {
    await this.saveLibraryPosition(positionMs);
    this.set({ library: null, episode: null });
    if (this.state.sessionId) {
      await this.advance();
      return;
    }
    this.detach();
    await this.deps.engine.stop().catch(() => undefined);
    this.set({ ...IDLE });
  }

  /** PATCH the library position of the episode playing from the library, if any. */
  private async saveLibraryPosition(positionMs?: number): Promise<void> {
    const item = this.state.library;
    if (!item) {
      return;
    }
    const ms =
      positionMs ?? (await this.deps.engine.getProgress()).positionMs;
    this.lastLibrarySaveAt = this.now();
    try {
      await this.deps.api.updateLibraryPosition(item.episode_id, ms);
    } catch {
      // Offline: the next save (or the server's last known position) will do.
    }
  }

  remote(command: RemoteCommand): void {
    if (command === 'next') {
      this.skip();
    } else if (command === 'previous') {
      this.back();
    } else if (command === 'play' && this.state.status === 'paused') {
      this.togglePlay();
    } else if (command === 'pause' && this.state.status === 'playing') {
      this.togglePlay();
    }
  }

  // --- progress ------------------------------------------------------------------------

  /** Once a second: progress, listening time, `play` events, keep-going availability. */
  async tick(): Promise<void> {
    const { status, phase, current, library } = this.state;
    if (status !== 'playing' || (!current && !library)) {
      return;
    }
    const { positionMs, durationMs } = await this.deps.engine.getProgress();
    if (library) {
      this.set({ positionMs, durationMs: durationMs || this.state.durationMs });
      if (this.now() - this.lastLibrarySaveAt >= LIBRARY_SAVE_EVERY_MS) {
        await this.saveLibraryPosition(positionMs);
      }
      return;
    }
    if (!current) {
      return;
    }
    if (phase === 'segment') {
      const delta = positionMs - this.lastPositionMs;
      if (delta > 0 && delta <= 2_500) {
        this.secondsPlayed += delta / 1000; // seeks and stalls don't count
      }
      if (
        this.secondsPlayed >=
        (this.playEventsLogged + 1) * PLAY_EVENT_EVERY_S
      ) {
        this.playEventsLogged = Math.floor(
          this.secondsPlayed / PLAY_EVENT_EVERY_S,
        );
        this.logFor(current, 'play', {
          position_ms: Math.round(positionMs),
          seconds_played: this.roundedSeconds(),
        });
      }
    }
    this.lastPositionMs = positionMs;
    if (this.justEnded && this.now() > this.justEnded.until) {
      this.justEnded = null;
    }
    this.set({
      positionMs,
      durationMs: durationMs || this.state.durationMs,
      canKeepGoing: this.keepGoingTarget(positionMs, durationMs) !== null,
    });
  }

  // --- internals -----------------------------------------------------------------------

  private keepGoingTarget(
    positionMs = this.state.positionMs,
    durationMs = this.state.durationMs,
  ): FeedSegment | null {
    const { phase, current } = this.state;
    if (!current || phase === 'episode') {
      return null;
    }
    if (
      phase === 'segment' &&
      durationMs > 0 &&
      durationMs - positionMs <= KEEP_GOING_BEFORE_END_MS
    ) {
      return current;
    }
    if (this.justEnded && this.now() <= this.justEnded.until) {
      return this.justEnded.segment;
    }
    return null;
  }

  private async trackEnded(): Promise<void> {
    const { phase, current, library } = this.state;
    if (library) {
      await this.leaveLibrary(library.duration_ms ?? undefined);
      return;
    }
    if (!current) {
      return;
    }
    if (phase === 'intro') {
      this.logFor(current, 'intro_heard', {});
      await this.load('segment', current.audio_url, current);
    } else if (phase === 'replay') {
      await this.load('segment', current.audio_url, current, this.resumeMs);
    } else if (phase === 'segment') {
      await this.tick(); // count the last second
      if (
        this.secondsPlayed >=
        (COMPLETE_FRACTION * current.duration_ms) / 1000
      ) {
        this.logFor(current, 'complete', {
          position_ms: current.duration_ms,
          seconds_played: this.roundedSeconds(),
        });
      }
      this.justEnded = {
        segment: current,
        until: this.now() + KEEP_GOING_AFTER_END_MS,
      };
      await this.advance();
    } else {
      await this.advance(); // the full episode ended: back to the feed
    }
  }

  private async trackFailed(): Promise<void> {
    const { phase, current, library } = this.state;
    if (library) {
      this.set({ notice: "Couldn't play that episode" });
      await this.leaveLibrary(this.state.positionMs);
      return;
    }
    if (current && phase === 'intro') {
      await this.load('segment', current.audio_url, current); // skip a broken intro
      return;
    }
    if (current && phase === 'replay') {
      await this.load('segment', current.audio_url, current, this.resumeMs);
      return;
    }
    this.set({ notice: "Couldn't play that one — moving on" });
    await this.advance();
  }

  /** Move to the next segment, refilling the queue from the feed as needed. */
  private async advance(): Promise<void> {
    const { current } = this.state;
    if (current) {
      this.history.push(current);
      this.history.splice(0, Math.max(0, this.history.length - HISTORY_LIMIT));
    }
    if (this.queue.length === 0) {
      await this.refill(); // fresh segments before falling back on demoted ones
    }
    const next = this.queue.shift() ?? this.demoted.shift();
    if (!next) {
      await this.deps.engine.stop().catch(() => undefined);
      this.set({
        status: 'out_of_segments',
        phase: null,
        current: null,
        episode: null,
        canKeepGoing: this.justEnded !== null,
      });
      return;
    }
    if (this.queue.length < MIN_QUEUE) {
      this.refill().then(() => this.prefetch());
    }
    await this.startItem(next);
  }

  private async startItem(segment: FeedSegment): Promise<void> {
    this.secondsPlayed = 0;
    this.lastPositionMs = 0;
    this.playEventsLogged = 0;
    this.set({ current: segment, episode: null, saved: false, error: null });
    this.logFor(segment, 'shown', {});
    await this.load('intro', segment.intro_audio_url, segment);
    this.prefetch();
  }

  private async load(
    phase: Phase,
    url: string,
    segment: FeedSegment,
    startMs = 0,
  ): Promise<void> {
    const track: TrackInfo = {
      url: await this.deps.cache.uriFor(url),
      title: segment.title ?? segment.show_name,
      artist: segment.show_name,
      artwork: segment.artwork_url,
    };
    this.lastPositionMs = startMs;
    this.set({
      phase,
      status: 'playing',
      positionMs: startMs,
      durationMs: phase === 'segment' ? segment.duration_ms : 0,
    });
    await this.deps.engine.load(track, startMs);
  }

  private refill(): Promise<void> {
    const sessionId = this.state.sessionId;
    if (!sessionId) {
      return Promise.resolve();
    }
    this.refilling ??= (async () => {
      try {
        const feed = await this.deps.api.fetchFeed({
          sessionId,
          exclude: [...this.known].slice(-MAX_EXCLUDE),
          limit: FEED_BATCH,
        });
        const fresh = feed.segments.filter(s => !this.known.has(s.id));
        for (const segment of fresh) {
          this.known.add(segment.id);
          this.rank.set(segment.id, this.rank.size);
        }
        // The server may not have the latest skips yet (events upload every 30 s).
        const { kept, demoted } = splitSimilar(fresh, this.recentSkips);
        this.queue.push(...kept);
        this.demote(demoted);
        this.set({});
      } catch {
        // Offline: keep playing what's queued; the next advance tries again.
      }
    })().finally(() => {
      this.refilling = null;
    });
    return this.refilling;
  }

  private prefetch(): Promise<void> {
    const urls: string[] = [];
    const { current, phase } = this.state;
    if (current && phase === 'intro') {
      urls.push(current.audio_url);
    }
    const ahead = [...this.queue, ...this.demoted].slice(0, PREFETCH_AHEAD);
    for (const s of ahead) {
      urls.push(s.intro_audio_url, s.audio_url);
    }
    return this.deps.cache.prefetch(urls);
  }

  /**
   * After a skip or not-for-me: move queued segments similar to `skipped` behind the rest
   * (task 22), so the next one is different, before the server knows about the skip.
   * Returns how many moved.
   */
  private avoidSimilar(skipped: FeedSegment): number {
    if (skipped.embedding.length === 0) {
      return 0;
    }
    this.recentSkips = [...this.recentSkips, skipped.embedding].slice(
      -RECENT_SKIPS,
    );
    const { kept, demoted } = splitSimilar(this.queue, [skipped.embedding]);
    if (demoted.length === 0) {
      return 0;
    }
    this.queue = kept;
    this.demote(demoted);
    if (this.queue.length < MIN_QUEUE) {
      this.refill().then(() => this.prefetch());
    }
    return demoted.length;
  }

  private demote(segments: FeedSegment[]): void {
    if (segments.length === 0) {
      return;
    }
    const order = (s: FeedSegment) => this.rank.get(s.id) ?? Infinity;
    this.demoted = [...this.demoted, ...segments].sort(
      (a, b) => order(a) - order(b),
    );
  }

  private async segmentPositionMs(): Promise<number> {
    if (this.state.phase !== 'segment') {
      return this.state.phase === 'replay' ? Math.round(this.resumeMs) : 0;
    }
    const { positionMs } = await this.deps.engine.getProgress();
    return Math.round(positionMs);
  }

  private roundedSeconds(): number {
    return Math.round(this.secondsPlayed * 10) / 10;
  }

  private logFor(
    segment: FeedSegment,
    type: Parameters<EventLog['log']>[0]['type'],
    fields: {
      position_ms?: number;
      seconds_played?: number;
      metadata?: Record<string, unknown>;
    },
  ): void {
    this.deps.events.log({
      type,
      session_id: this.state.sessionId,
      segment_id: segment.id,
      vehicle_moving: true, // v1 assumes the car is moving (no motion detection yet)
      ...fields,
    });
  }
}
