import { api } from './client';
import type { Feed } from './types';

/**
 * GET /feed: the next ranked segments for a drive session (1-20, default 10).
 * `exclude` lists segment ids the app already holds, so they aren't served again.
 */
export async function fetchFeed(input: {
  sessionId: string;
  exclude?: string[];
  limit?: number;
}): Promise<Feed> {
  const params: Record<string, string | number> = {
    session_id: input.sessionId,
  };
  if (input.exclude?.length) {
    params.exclude = input.exclude.join(',');
  }
  if (input.limit !== undefined) {
    params.limit = input.limit;
  }
  const { data } = await api.get<Feed>('/feed', { params });
  return data;
}
