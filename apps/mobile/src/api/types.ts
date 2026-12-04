/** Shapes returned by the pod_tok API (services/api). Keep in sync with the routers. */

export type AuthProvider = 'email' | 'apple' | 'google';

export interface User {
  id: string;
  email: string | null;
  auth_provider: AuthProvider;
  onboarding_completed: boolean;
  family_mode: boolean;
}

export interface TokenResponse {
  access_token: string;
  token_type: 'bearer';
  expires_in: number;
  user: User;
}

export interface Topic {
  id: number;
  slug: string;
  name: string;
  parent_id: number | null;
}

export interface SubscriptionImport {
  feeds_in_file: number;
  matched_shows: number;
  unmatched_feed_urls: string[];
}

export interface OnboardingState {
  topic_ids: number[];
  family_mode: boolean;
  onboarding_completed: boolean;
  subscribed_shows: number;
  subscription_import: SubscriptionImport | null;
}

/** One segment of GET /feed (services/api/src/podtok_api/routers/feed.py). */
export interface FeedSegment {
  id: string;
  episode_id: string;
  show_id: string;
  show_name: string;
  artwork_url: string | null;
  title: string | null;
  topics: string[];
  duration_ms: number;
  audio_url: string;
  intro_audio_url: string;
  /** 384 floats, unit length: for on-device reranking after skips. */
  embedding: number[];
  slot: 'ranked' | 'exploration';
}

export interface Feed {
  session_id: string;
  segments: FeedSegment[];
}
