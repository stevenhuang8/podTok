import { useState } from 'react';

import { errorMessage } from '../../api/client';
import { submitOnboarding } from '../../api/onboarding';
import { useAuth, useUser } from '../../auth/AuthContext';
import type { OpmlFile } from '../../navigation/types';

/**
 * Submit onboarding and mark the user onboarded. The navigator switches to the main app as
 * soon as the cached user says onboarding is complete, so there's no explicit navigation.
 */
export function useFinishOnboarding() {
  const { updateUser } = useAuth();
  const user = useUser();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const finish = async (input: {
    topicIds: number[];
    familyMode: boolean;
    opml?: OpmlFile | null;
  }) => {
    setBusy(true);
    setError(null);
    try {
      const state = await submitOnboarding(input);
      await updateUser({
        ...user,
        family_mode: state.family_mode,
        onboarding_completed: state.onboarding_completed,
      });
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };

  return { finish, busy, error };
}
