import AsyncStorage from '@react-native-async-storage/async-storage';
import { isAxiosError } from 'axios';
import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';

import * as authApi from '../api/auth';
import { setUnauthorizedHandler } from '../api/client';
import type { TokenResponse, User } from '../api/types';
import { tokenStore } from './tokenStore';

const USER_KEY = 'podtok.auth.user';

export type AuthState =
  | { status: 'loading' }
  | { status: 'signedOut' }
  | { status: 'signedIn'; user: User };

interface AuthContextValue {
  state: AuthState;
  signIn(email: string, password: string): Promise<void>;
  signUp(email: string, password: string): Promise<void>;
  signOut(): Promise<void>;
  /** Replace the cached user, e.g. after onboarding or a settings change. */
  updateUser(user: User): Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

async function readCachedUser(): Promise<User | null> {
  const raw = await AsyncStorage.getItem(USER_KEY);
  try {
    return raw ? (JSON.parse(raw) as User) : null;
  } catch {
    return null;
  }
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: 'loading' });

  const signOut = useCallback(async () => {
    await Promise.all([tokenStore.clear(), AsyncStorage.removeItem(USER_KEY)]);
    setState({ status: 'signedOut' });
  }, []);

  const updateUser = useCallback(async (user: User) => {
    await AsyncStorage.setItem(USER_KEY, JSON.stringify(user));
    setState({ status: 'signedIn', user });
  }, []);

  const startSession = useCallback(
    async (response: TokenResponse) => {
      await tokenStore.set(response.access_token);
      await updateUser(response.user);
    },
    [updateUser],
  );

  // Restore the session on launch. Offline (common in a car) falls back to the cached user.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const token = await tokenStore.load();
      if (!token) {
        if (!cancelled) setState({ status: 'signedOut' });
        return;
      }
      try {
        const user = await authApi.fetchMe();
        if (!cancelled) await updateUser(user);
      } catch (error) {
        if (cancelled) return;
        if (isAxiosError(error) && error.response?.status === 401) {
          await signOut();
          return;
        }
        const cached = await readCachedUser();
        if (cached) setState({ status: 'signedIn', user: cached });
        else await signOut();
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [signOut, updateUser]);

  // Any 401 from the API means the token is no longer valid.
  useEffect(() => {
    setUnauthorizedHandler(() => {
      signOut();
    });
    return () => setUnauthorizedHandler(null);
  }, [signOut]);

  const value = useMemo<AuthContextValue>(
    () => ({
      state,
      signIn: async (email, password) =>
        startSession(await authApi.signIn(email.trim(), password)),
      signUp: async (email, password) =>
        startSession(await authApi.signUp(email.trim(), password)),
      signOut,
      updateUser,
    }),
    [state, startSession, signOut, updateUser],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside <AuthProvider>');
  }
  return ctx;
}

/** The signed-in user; only for screens rendered behind the auth gate. */
export function useUser(): User {
  const { state } = useAuth();
  if (state.status !== 'signedIn') {
    throw new Error('useUser called while signed out');
  }
  return state.user;
}
