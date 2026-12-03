import React, { useState } from 'react';

import { errorMessage } from '../../api/client';
import { Button, ErrorText, TextField } from '../../components/ui';

export const MIN_PASSWORD_LENGTH = 8;

/** Email + password form shared by sign-in and sign-up. */
export function EmailAuthForm({
  submitLabel,
  onSubmit,
  newPassword = false,
}: {
  submitLabel: string;
  onSubmit: (email: string, password: string) => Promise<void>;
  newPassword?: boolean;
}) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    if (!email.includes('@')) {
      setError('Enter your email address.');
      return;
    }
    if (newPassword && password.length < MIN_PASSWORD_LENGTH) {
      setError(
        `Use at least ${MIN_PASSWORD_LENGTH} characters for your password.`,
      );
      return;
    }
    setError(null);
    setBusy(true);
    try {
      await onSubmit(email, password);
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };

  return (
    <>
      <TextField
        label="Email"
        testID="email"
        value={email}
        onChangeText={setEmail}
        autoCapitalize="none"
        autoComplete="email"
        keyboardType="email-address"
        textContentType="emailAddress"
        returnKeyType="next"
      />
      <TextField
        label="Password"
        testID="password"
        value={password}
        onChangeText={setPassword}
        secureTextEntry
        autoComplete={newPassword ? 'new-password' : 'current-password'}
        textContentType={newPassword ? 'newPassword' : 'password'}
        returnKeyType="go"
        onSubmitEditing={submit}
      />
      {error ? <ErrorText>{error}</ErrorText> : null}
      <Button
        testID="submit"
        label={submitLabel}
        onPress={submit}
        loading={busy}
      />
    </>
  );
}
