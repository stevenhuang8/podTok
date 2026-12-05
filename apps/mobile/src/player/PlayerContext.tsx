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
  saveToLibrary,
  startSession,
} from '../api/drive';
import { fetchFeed } from '../api/feed';
import { FsAudioCache } from './audioCache';
import { TrackPlayerEngine } from './engine';
import { EventQueue } from './eventQueue';
import { PlayerController, type PlayerDeps } from './PlayerController';

const PlayerContext = createContext<PlayerController | null>(null);

export function createPlayer(overrides: Partial<PlayerDeps> = {}) {
  const events = overrides.events ?? new EventQueue();
  return new PlayerController({
    engine: new TrackPlayerEngine(),
    cache: new FsAudioCache(),
    api: {
      startSession,
      endSession,
      fetchFeed,
      continueEpisode,
      saveToLibrary,
    },
    ...overrides,
    events,
  });
}

/**
 * One player for the signed-in app. Mounted inside the main tabs, so signing out unmounts
 * it: the drive ends (audio stops, events are flushed) and listeners are removed.
 */
export function PlayerProvider({
  children,
  player: given,
}: {
  children: React.ReactNode;
  player?: PlayerController;
}) {
  const player = useMemo(() => given ?? createPlayer(), [given]);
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
