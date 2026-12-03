import React, { useState } from 'react';

import { errorMessage } from '../../api/client';
import { submitOnboarding } from '../../api/onboarding';
import { useAuth, useUser } from '../../auth/AuthContext';
import { Body, Button, ErrorText, Screen, Title } from '../../components/ui';
import type { OnboardingScreenProps } from '../../navigation/types';

// Placeholders for the navigation skeleton (task 19); the real screens come in task 20.

export function TopicSelectionScreen({
  navigation,
}: OnboardingScreenProps<'TopicSelection'>) {
  return (
    <Screen>
      <Title>Pick your topics</Title>
      <Body muted>Step 1 of 3</Body>
      <Button
        label="Next"
        onPress={() => navigation.navigate('OPMLImport', { topicIds: [] })}
      />
    </Screen>
  );
}

export function OPMLImportScreen({
  navigation,
  route,
}: OnboardingScreenProps<'OPMLImport'>) {
  return (
    <Screen>
      <Title>Import subscriptions</Title>
      <Body muted>Step 2 of 3</Body>
      <Button
        label="Next"
        onPress={() =>
          navigation.navigate('FamilyMode', {
            topicIds: route.params.topicIds,
            opml: null,
          })
        }
      />
    </Screen>
  );
}

export function FamilyModeScreen({
  route,
}: OnboardingScreenProps<'FamilyMode'>) {
  const { updateUser } = useAuth();
  const user = useUser();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const finish = async () => {
    setBusy(true);
    try {
      const state = await submitOnboarding({
        topicIds: route.params.topicIds,
        familyMode: false,
        opml: route.params.opml,
      });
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

  return (
    <Screen>
      <Title>Family mode</Title>
      <Body muted>Step 3 of 3</Body>
      {error ? <ErrorText>{error}</ErrorText> : null}
      <Button testID="finish" label="Finish" onPress={finish} loading={busy} />
    </Screen>
  );
}
