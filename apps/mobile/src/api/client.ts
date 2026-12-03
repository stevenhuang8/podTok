import axios, { AxiosError, isAxiosError } from 'axios';

import { tokenStore } from '../auth/tokenStore';
import { API_URL, REQUEST_TIMEOUT_MS } from '../config';

export const api = axios.create({
  baseURL: API_URL,
  timeout: REQUEST_TIMEOUT_MS,
  headers: { Accept: 'application/json' },
});

// Attach the JWT to every request.
api.interceptors.request.use(config => {
  const token = tokenStore.get();
  if (token) {
    config.headers.set('Authorization', `Bearer ${token}`);
  }
  return config;
});

type UnauthorizedHandler = () => void;
let onUnauthorized: UnauthorizedHandler | null = null;

/** Called when an authenticated request gets a 401 (expired or revoked token). */
export function setUnauthorizedHandler(
  handler: UnauthorizedHandler | null,
): void {
  onUnauthorized = handler;
}

api.interceptors.response.use(undefined, (error: AxiosError) => {
  const hadToken = Boolean(error.config?.headers?.Authorization);
  if (error.response?.status === 401 && hadToken) {
    onUnauthorized?.();
  }
  return Promise.reject(error);
});

/** A user-facing message for a failed request. */
export function errorMessage(error: unknown): string {
  if (isAxiosError(error)) {
    if (!error.response) {
      return "Can't reach pod_tok. Check your connection and try again.";
    }
    const detail = (error.response.data as { detail?: unknown } | undefined)
      ?.detail;
    if (typeof detail === 'string') {
      return detail;
    }
    if (error.response.status === 422) {
      return 'Please check what you entered.';
    }
  }
  return 'Something went wrong. Please try again.';
}
