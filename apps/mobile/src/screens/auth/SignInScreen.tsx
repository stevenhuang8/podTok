import React from 'react';

import { useAuth } from '../../auth/AuthContext';
import { Body, Button, Screen, Title } from '../../components/ui';
import type { AuthScreenProps } from '../../navigation/types';
import { EmailAuthForm } from './EmailAuthForm';

export function SignInScreen({ navigation }: AuthScreenProps<'SignIn'>) {
  const { signIn } = useAuth();
  return (
    <Screen scroll>
      <Title>pod_tok</Title>
      <Body muted>
        Short podcast segments for the drive. Set it up now, listen hands-free.
      </Body>
      <EmailAuthForm submitLabel="Sign in" onSubmit={signIn} />
      {/* Sign in with Apple / Google buttons go here once client IDs are configured. */}
      <Button
        variant="ghost"
        label="New here? Create an account"
        onPress={() => navigation.navigate('SignUp')}
      />
    </Screen>
  );
}
