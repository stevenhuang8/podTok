import React from 'react';

import { useAuth, useUser } from '../../auth/AuthContext';
import { Body, Button, Screen, Title } from '../../components/ui';

// Placeholders for the navigation skeleton (task 19).
// Feed player: task 21. Library and Settings: task 23.

export function FeedScreen() {
  return (
    <Screen>
      <Title>Now playing</Title>
      <Body muted>The drive feed player arrives in task 21.</Body>
    </Screen>
  );
}

export function LibraryScreen() {
  return (
    <Screen>
      <Title>Library</Title>
      <Body muted>Episodes you save while driving show up here.</Body>
    </Screen>
  );
}

export function SettingsScreen() {
  const { signOut } = useAuth();
  const user = useUser();
  return (
    <Screen>
      <Title>Settings</Title>
      <Body>{user.email ?? 'Signed in'}</Body>
      <Body muted>Family mode: {user.family_mode ? 'on' : 'off'}</Body>
      <Button
        testID="sign-out"
        variant="secondary"
        label="Sign out"
        onPress={signOut}
      />
    </Screen>
  );
}
