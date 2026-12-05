import { api } from './client';
import type { User } from './types';

/** PATCH /me: change account settings; only the fields given are changed. */
export async function updateMe(changes: {
  family_mode?: boolean;
}): Promise<User> {
  const { data } = await api.patch<User>('/me', changes);
  return data;
}
