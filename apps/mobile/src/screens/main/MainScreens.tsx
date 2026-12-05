import React from 'react';

import { useAuth, useUser } from '../../auth/AuthContext';
import { Body, Button, Screen, Title } from '../../components/ui';

// Placeholders for the navigation skeleton (task 19). Library and Settings: task 23.
// The feed player (task 21) is in FeedScreen.tsx.

export { FeedScreen } from './FeedScreen';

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
