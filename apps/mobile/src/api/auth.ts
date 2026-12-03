import { api } from './client';
import type { TokenResponse, User } from './types';

export async function signUp(
  email: string,
  password: string,
): Promise<TokenResponse> {
  const { data } = await api.post<TokenResponse>('/auth/signup', {
    email,
    password,
  });
  return data;
}

export async function signIn(
  email: string,
  password: string,
): Promise<TokenResponse> {
  const { data } = await api.post<TokenResponse>('/auth/signin', {
    email,
    password,
  });
  return data;
}

export async function fetchMe(): Promise<User> {
  const { data } = await api.get<User>('/me');
  return data;
}
