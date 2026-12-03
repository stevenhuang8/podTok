import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios';

import { api } from '../src/api/client';
import type { User } from '../src/api/types';

export interface FakeRequest {
  method: string;
  url: string;
  headers: Record<string, unknown>;
  data: unknown;
}

type Handler = (
  req: FakeRequest,
) => { status: number; data?: unknown } | undefined;

/**
 * Replace the API client's HTTP transport with in-memory routes. The real client, its
 * interceptors and every caller still run; only the network is faked.
 */
export function fakeApi(routes: Record<string, Handler>) {
  const requests: FakeRequest[] = [];
  const adapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
    const req: FakeRequest = {
      method: (config.method ?? 'get').toUpperCase(),
      url: config.url ?? '',
      headers: config.headers.toJSON() as Record<string, unknown>,
      data:
        typeof config.data === 'string' ? JSON.parse(config.data) : config.data,
    };
    requests.push(req);
    const handler = routes[`${req.method} ${req.url}`];
    const res = handler?.(req) ?? {
      status: 404,
      data: { detail: 'Not Found' },
    };
    const response = {
      data: res.data,
      status: res.status,
      statusText: String(res.status),
      headers: {},
      config,
      request: {},
    };
    if (res.status >= 400) {
      const { AxiosError } = jest.requireActual('axios');
      throw new AxiosError(
        `HTTP ${res.status}`,
        String(res.status),
        config,
        {},
        response,
      );
    }
    return response;
  };
  api.defaults.adapter = adapter;
  return requests;
}

export const newUser: User = {
  id: '11111111-1111-1111-1111-111111111111',
  email: 'driver@example.com',
  auth_provider: 'email',
  onboarding_completed: false,
  family_mode: false,
};

export const tokenFor = (user: User) => ({
  access_token: 'jwt-token',
  token_type: 'bearer' as const,
  expires_in: 604800,
  user,
});

/**
 * The fields of a multipart body, by name. Handles React Native's FormData (getParts) and
 * the standard one (entries), whichever the test environment provides.
 */
export function formFields(data: unknown): Record<string, unknown[]> {
  const out: Record<string, unknown[]> = {};
  const add = (name: string, value: unknown) => {
    (out[name] ??= []).push(value);
  };
  const form = data as {
    getParts?: () => Array<{
      fieldName: string;
      string?: string;
      uri?: string;
      name?: string;
      type?: string;
    }>;
    entries?: () => Iterable<[string, unknown]>;
  };
  if (typeof form.getParts === 'function') {
    for (const part of form.getParts()) {
      add(
        part.fieldName,
        part.uri
          ? { uri: part.uri, name: part.name, type: part.type }
          : part.string,
      );
    }
  } else if (typeof form.entries === 'function') {
    for (const [name, value] of form.entries()) {
      add(name, value);
    }
  }
  return out;
}
