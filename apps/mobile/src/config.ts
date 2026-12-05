import { Platform } from 'react-native';

/**
 * Base URL of the pod_tok API.
 *
 * In development the simulator/emulator talks to the API on the host machine (`make api`):
 * the iOS simulator shares the host's localhost, the Android emulator reaches it at 10.0.2.2.
 * On a physical device, set DEV_API_URL_OVERRIDE to the host's LAN address.
 */
const DEV_API_URL_OVERRIDE: string | null = null;
const PRODUCTION_API_URL = 'https://api.podtok.invalid'; // set when there is a deployment

export const API_URL: string = __DEV__
  ? DEV_API_URL_OVERRIDE ??
    (Platform.OS === 'android'
      ? 'http://10.0.2.2:8000'
      : 'http://localhost:8000')
  : PRODUCTION_API_URL;

export const REQUEST_TIMEOUT_MS = 15_000;

/** Legal pages linked from Settings → About. Placeholders until the site exists. */
export const PRIVACY_POLICY_URL = 'https://podtok.invalid/privacy';
export const TERMS_URL = 'https://podtok.invalid/terms';
