import type { OpmlFile } from '../navigation/types';
import { api } from './client';
import type { OnboardingState, Topic } from './types';

export async function fetchTopics(): Promise<Topic[]> {
  const { data } = await api.get<Topic[]>('/topics');
  return data;
}

export async function fetchOnboarding(): Promise<OnboardingState> {
  const { data } = await api.get<OnboardingState>('/onboarding');
  return data;
}

/**
 * POST /onboarding as multipart form data. Every field may be empty: that is how the
 * listener skips onboarding.
 */
export async function submitOnboarding(input: {
  topicIds: number[];
  familyMode: boolean;
  opml?: OpmlFile | null;
}): Promise<OnboardingState> {
  const form = new FormData();
  for (const id of input.topicIds) {
    form.append('topic_ids', String(id));
  }
  form.append('family_mode', input.familyMode ? 'true' : 'false');
  if (input.opml) {
    // React Native's FormData takes {uri, name, type} for files.
    form.append('opml_file', input.opml as unknown as Blob);
  }
  const { data } = await api.post<OnboardingState>('/onboarding', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return data;
}
