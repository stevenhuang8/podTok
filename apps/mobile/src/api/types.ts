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
  /** Where the segment sits in its episode. */
  start_ms: number;
  end_ms: number;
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

export interface DriveSession {
  id: string;
  started_at: string;
  ended_at: string | null;
  expected_duration_ms: number | null;
  route_type: string | null;
  session_intent_topic: string | null;
}

/** GET /episodes/{id}/continue: the full episode, to play from start_ms. */
export interface EpisodeContinue {
  episode_id: string;
  title: string;
  show_id: string;
  show_title: string;
  artwork_url: string | null;
  audio_url: string;
  duration_ms: number | null;
  start_ms: number;
}

export type PlaybackEventType =
  | 'shown'
  | 'intro_heard'
  | 'play'
  | 'skip'
  | 'complete'
  | 'rewind'
  | 'voice_command'
  | 'not_for_me'
  | 'more_like_this'
  | 'keep_going'
  | 'save'
  | 'survey_answer'
  | 'drive_start'
  | 'drive_end';

/** One item of POST /events. */
export interface PlaybackEvent {
  id: string;
  session_id: string | null;
  segment_id: string | null;
  type: PlaybackEventType;
  position_ms?: number;
  seconds_played?: number;
  vehicle_moving?: boolean;
  ts: string;
  metadata?: Record<string, unknown>;
}

export interface EventBatchResult {
  accepted: number;
  inserted: number;
  duplicates: number;
}

/** GET /library item: a saved episode and where the listener got to (episode ms). */
export interface LibraryItem {
  episode_id: string;
  title: string;
  show_id: string;
  show_title: string;
  artwork_url: string | null;
  audio_url: string;
  duration_ms: number | null;
  position_ms: number;
  saved_at: string;
}
