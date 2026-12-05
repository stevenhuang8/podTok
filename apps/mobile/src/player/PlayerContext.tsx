import React, {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useSyncExternalStore,
} from 'react';

import {
  continueEpisode,
  endSession,
  postEvents,
  saveToLibrary,
  startSession,
} from '../api/drive';
import { fetchFeed } from '../api/feed';
import { updateLibraryPosition } from '../api/library';
import { FsAudioCache } from './audioCache';
import { TrackPlayerEngine } from './engine';
import { EventQueue, eventStorageKey } from './eventQueue';
import { PlayerController, type PlayerDeps } from './PlayerController';

const PlayerContext = createContext<PlayerController | null>(null);

export const playerApi = {
  startSession,
  endSession,
  fetchFeed,
  continueEpisode,
  saveToLibrary,
  updateLibraryPosition,
};

export function createPlayer(
  userId: string,
  overrides: Partial<PlayerDeps> = {},
) {
  return new PlayerController({
    engine: new TrackPlayerEngine(),
    cache: new FsAudioCache(),
    api: playerApi,
    events: new EventQueue(postEvents, eventStorageKey(userId)),
    ...overrides,
  });
}

/**
 * One player for the signed-in app. Mounted inside the main tabs, so signing out unmounts
 * it: the drive ends (audio stops) and listeners are removed. Settings ends the drive
 * before signing out, so the final events are uploaded while the token is still valid.
 */
export function PlayerProvider({
  children,
  userId,
  player: given,
}: {
  children: React.ReactNode;
  /** Whose events these are (the event queue is stored per user). */
  userId: string;
  player?: PlayerController;
}) {
  const player = useMemo(
    () => given ?? createPlayer(userId),
    [given, userId],
  );
  useEffect(() => {
    const events = player.events;
    const stop = events instanceof EventQueue ? events.start() : undefined;
    return () => {
      stop?.();
      player.endDrive().finally(() => player.dispose());
    };
  }, [player]);
  return (
    <PlayerContext.Provider value={player}>{children}</PlayerContext.Provider>
  );
}

export function usePlayer(): PlayerController {
  const player = useContext(PlayerContext);
  if (!player) {
    throw new Error('usePlayer needs a PlayerProvider');
  }
  return player;
}

export function usePlayerState() {
  const player = usePlayer();
  return useSyncExternalStore(player.subscribe, player.getState);
}
