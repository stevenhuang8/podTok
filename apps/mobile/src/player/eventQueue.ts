import AsyncStorage from '@react-native-async-storage/async-storage';
import { isAxiosError } from 'axios';
import { AppState } from 'react-native';

import { postEvents } from '../api/drive';
import type { PlaybackEvent } from '../api/types';
import { uuid4 } from './uuid';

const STORAGE_KEY = 'podtok.events.v1';
export const MAX_STORED_EVENTS = 2000; // oldest are dropped beyond this (a long offline spell)
export const BATCH_SIZE = 100; // the server's limit per POST /events
export const FLUSH_INTERVAL_MS = 30_000;

export type NewEvent = Omit<PlaybackEvent, 'id' | 'ts'> & { ts?: Date };

export interface EventLog {
  log(event: NewEvent): void;
  flush(): Promise<void>;
}

/**
 * Playback events, kept in AsyncStorage until the server has them, so nothing is lost
 * offline or if the app is killed. Uploaded every 30 s and when the app goes to the
 * background (`start`), and on demand (`flush`). A batch the server rejects as invalid
 * (400/422) is dropped, since sending it again can't succeed; anything else (offline, 5xx,
 * 401, 429) stays queued for the next try.
 */
export class EventQueue implements EventLog {
  private pending: PlaybackEvent[] = [];
  private readonly loaded: Promise<void>;
  private flushing: Promise<void> | null = null;

  constructor(
    private readonly send: (
      events: PlaybackEvent[],
    ) => Promise<unknown> = postEvents,
  ) {
    this.loaded = this.load();
  }

  get size(): number {
    return this.pending.length;
  }

  log(event: NewEvent): void {
    const { ts, ...rest } = event;
    this.pending.push({
      ...rest,
      id: uuid4(),
      ts: (ts ?? new Date()).toISOString(),
    });
    if (this.pending.length > MAX_STORED_EVENTS) {
      this.pending.splice(0, this.pending.length - MAX_STORED_EVENTS);
    }
    this.persist();
  }

  flush(): Promise<void> {
    this.flushing ??= this.upload().finally(() => {
      this.flushing = null;
    });
    return this.flushing;
  }

  /** Upload periodically and on backgrounding. Returns a function that stops it. */
  start(intervalMs = FLUSH_INTERVAL_MS): () => void {
    const timer = setInterval(() => this.flush(), intervalMs);
    const sub = AppState.addEventListener('change', state => {
      if (state !== 'active') {
        this.flush();
      }
    });
    return () => {
      clearInterval(timer);
      sub.remove();
    };
  }

  private async upload(): Promise<void> {
    await this.loaded;
    while (this.pending.length > 0) {
      const batch = this.pending.slice(0, BATCH_SIZE);
      try {
        await this.send(batch);
      } catch (error) {
        const status = isAxiosError(error) ? error.response?.status : undefined;
        if (status !== 400 && status !== 422) {
          return; // offline or a server problem: keep everything for the next flush
        }
      }
      const sent = new Set(batch.map(e => e.id));
      this.pending = this.pending.filter(e => !sent.has(e.id));
      this.persist();
    }
  }

  private async load(): Promise<void> {
    try {
      const raw = await AsyncStorage.getItem(STORAGE_KEY);
      const stored: PlaybackEvent[] = raw ? JSON.parse(raw) : [];
      const known = new Set(this.pending.map(e => e.id));
      // Events logged before loading finished go after the stored ones.
      this.pending = [...stored.filter(e => !known.has(e.id)), ...this.pending];
    } catch {
      // Unreadable storage: start empty rather than block playback.
    }
  }

  private persist(): void {
    AsyncStorage.setItem(STORAGE_KEY, JSON.stringify(this.pending)).catch(
      () => undefined,
    );
  }
}
