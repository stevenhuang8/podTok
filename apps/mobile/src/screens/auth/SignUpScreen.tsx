import React from 'react';

import { useAuth } from '../../auth/AuthContext';
import { Body, Button, Screen, Title } from '../../components/ui';
import type { AuthScreenProps } from '../../navigation/types';
import { EmailAuthForm } from './EmailAuthForm';

export function SignUpScreen({ navigation }: AuthScreenProps<'SignUp'>) {
  const { signUp } = useAuth();
  return (
    <Screen scroll>
      <Title>Create account</Title>
      <Body muted>Takes a minute. Do it while parked.</Body>
      <EmailAuthForm
        submitLabel="Create account"
        onSubmit={signUp}
        newPassword
      />
      <Button
        variant="ghost"
        label="Already have an account? Sign in"
        onPress={() => navigation.navigate('SignIn')}
      />
    </Screen>
  );
}
