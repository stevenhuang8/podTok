import AsyncStorage from '@react-native-async-storage/async-storage';

const TOKEN_KEY = 'podtok.auth.token';

/**
 * The access token, persisted in AsyncStorage and cached in memory so the API client can
 * read it synchronously on every request.
 */
let cached: string | null = null;

export const tokenStore = {
  /** Read the persisted token into memory (call once at startup). */
  async load(): Promise<string | null> {
    cached = await AsyncStorage.getItem(TOKEN_KEY);
    return cached;
  },
  get(): string | null {
    return cached;
  },
  async set(token: string): Promise<void> {
    cached = token;
    await AsyncStorage.setItem(TOKEN_KEY, token);
  },
  async clear(): Promise<void> {
    cached = null;
    await AsyncStorage.removeItem(TOKEN_KEY);
  },
};

export const TOKEN_STORAGE_KEY = TOKEN_KEY;
