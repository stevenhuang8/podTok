import TrackPlayer, {
  AppKilledPlaybackBehavior,
  Capability,
  Event,
} from 'react-native-track-player';

export interface TrackInfo {
  url: string;
  title: string;
  artist: string;
  artwork?: string | null;
}

export type RemoteCommand = 'play' | 'pause' | 'next' | 'previous';

export interface Progress {
  positionMs: number;
  durationMs: number;
}

/**
 * What the player controller needs from an audio engine: one track at a time. Tests use a
 * fake; the app uses react-native-track-player.
 */
export interface AudioEngine {
  setup(): Promise<void>;
  /** Replace the current track and start playing it, from `startMs`. */
  load(track: TrackInfo, startMs?: number): Promise<void>;
  play(): Promise<void>;
  pause(): Promise<void>;
  stop(): Promise<void>;
  seekTo(ms: number): Promise<void>;
  getProgress(): Promise<Progress>;
  /** The current track played to its end. */
  onEnded(listener: () => void): () => void;
  onError(listener: (message: string) => void): () => void;
  /** Lock screen, headphones, car steering-wheel buttons. */
  onRemote(listener: (command: RemoteCommand) => void): () => void;
}

/**
 * react-native-track-player backed engine. Background playback needs iOS's `audio`
 * background mode (set in Info.plist) and, on Android, the player's foreground service,
 * which track-player runs while playing.
 */
export class TrackPlayerEngine implements AudioEngine {
  private setupDone: Promise<void> | null = null;

  setup(): Promise<void> {
    this.setupDone ??= (async () => {
      try {
        await TrackPlayer.setupPlayer({ autoHandleInterruptions: true });
      } catch (error) {
        // Already set up (e.g. after a JS reload): fine.
        if (!String(error).includes('already been initialized')) {
          throw error;
        }
      }
      await TrackPlayer.updateOptions({
        capabilities: [
          Capability.Play,
          Capability.Pause,
          Capability.SkipToNext,
          Capability.SkipToPrevious,
        ],
        notificationCapabilities: [
          Capability.Play,
          Capability.Pause,
          Capability.SkipToNext,
          Capability.SkipToPrevious,
        ],
        android: {
          appKilledPlaybackBehavior:
            AppKilledPlaybackBehavior.StopPlaybackAndRemoveNotification,
        },
      });
    })();
    return this.setupDone;
  }

  async load(track: TrackInfo, startMs = 0): Promise<void> {
    await TrackPlayer.load({
      url: track.url,
      title: track.title,
      artist: track.artist,
      artwork: track.artwork ?? undefined,
    });
    if (startMs > 0) {
      await TrackPlayer.seekTo(startMs / 1000);
    }
    await TrackPlayer.play();
  }

  play = () => TrackPlayer.play();
  pause = () => TrackPlayer.pause();
  stop = () => TrackPlayer.reset();
  seekTo = (ms: number) => TrackPlayer.seekTo(ms / 1000);

  async getProgress(): Promise<Progress> {
    const { position, duration } = await TrackPlayer.getProgress();
    return { positionMs: position * 1000, durationMs: duration * 1000 };
  }

  onEnded(listener: () => void): () => void {
    const sub = TrackPlayer.addEventListener(Event.PlaybackQueueEnded, () =>
      listener(),
    );
    return () => sub.remove();
  }

  onError(listener: (message: string) => void): () => void {
    const sub = TrackPlayer.addEventListener(Event.PlaybackError, e =>
      listener(e.message),
    );
    return () => sub.remove();
  }

  onRemote(listener: (command: RemoteCommand) => void): () => void {
    const subs = [
      TrackPlayer.addEventListener(Event.RemotePlay, () => listener('play')),
      TrackPlayer.addEventListener(Event.RemotePause, () => listener('pause')),
      TrackPlayer.addEventListener(Event.RemoteNext, () => listener('next')),
      TrackPlayer.addEventListener(Event.RemotePrevious, () =>
        listener('previous'),
      ),
    ];
    return () => subs.forEach(s => s.remove());
  }
}

/**
 * Registered in index.js. Remote commands are handled by the controller through
 * `onRemote` (the JS context stays alive while audio plays in the background), so the
 * service itself has nothing to do; track-player requires one on Android.
 */
export async function playbackService(): Promise<void> {}
