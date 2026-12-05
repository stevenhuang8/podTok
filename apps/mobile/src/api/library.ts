import { api } from './client';
import type { LibraryItem } from './types';

/** Saved episodes, most recently saved first. */
export async function fetchLibrary(): Promise<LibraryItem[]> {
  const { data } = await api.get<LibraryItem[]>('/library');
  return data;
}

/** Idempotent: removing an episode that isn't saved also succeeds. */
export async function removeFromLibrary(episodeId: string): Promise<void> {
  await api.delete(`/library/${episodeId}`);
}

export async function updateLibraryPosition(
  episodeId: string,
  positionMs: number,
): Promise<void> {
  await api.patch(`/library/${episodeId}`, {
    position_ms: Math.max(0, Math.round(positionMs)),
  });
}
