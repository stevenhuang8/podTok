import { api } from './client';
import type {
  DriveSession,
  EpisodeContinue,
  EventBatchResult,
  PlaybackEvent,
} from './types';

export async function startSession(): Promise<DriveSession> {
  const { data } = await api.post<DriveSession>('/sessions', {});
  return data;
}

export async function endSession(
  sessionId: string,
  endedAt: Date,
): Promise<DriveSession> {
  const { data } = await api.patch<DriveSession>(`/sessions/${sessionId}`, {
    ended_at: endedAt.toISOString(),
  });
  return data;
}

/** POST /events: at most 100 per call; re-sending is harmless (ids are idempotent). */
export async function postEvents(
  events: PlaybackEvent[],
): Promise<EventBatchResult> {
  const { data } = await api.post<EventBatchResult>('/events', { events });
  return data;
}

export async function continueEpisode(
  episodeId: string,
  fromMs: number,
): Promise<EpisodeContinue> {
  const { data } = await api.get<EpisodeContinue>(
    `/episodes/${episodeId}/continue`,
    { params: { from_ms: Math.max(0, Math.round(fromMs)) } },
  );
  return data;
}

export async function saveToLibrary(
  episodeId: string,
  positionMs: number,
): Promise<void> {
  await api.post('/library', {
    episode_id: episodeId,
    position_ms: Math.max(0, Math.round(positionMs)),
  });
}
