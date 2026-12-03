import type { BottomTabScreenProps } from '@react-navigation/bottom-tabs';
import type { NativeStackScreenProps } from '@react-navigation/native-stack';

export type AuthStackParamList = {
  SignIn: undefined;
  SignUp: undefined;
};

export type OnboardingStackParamList = {
  TopicSelection: undefined;
  OPMLImport: { topicIds: number[] };
  FamilyMode: { topicIds: number[]; opml: OpmlFile | null };
};

export type MainTabParamList = {
  Feed: undefined;
  Library: undefined;
  Settings: undefined;
};

/** A picked OPML file, as sent to POST /onboarding (multipart). */
export interface OpmlFile {
  uri: string;
  name: string;
  type: string;
}

export type AuthScreenProps<T extends keyof AuthStackParamList> =
  NativeStackScreenProps<AuthStackParamList, T>;
export type OnboardingScreenProps<T extends keyof OnboardingStackParamList> =
  NativeStackScreenProps<OnboardingStackParamList, T>;
export type MainTabProps<T extends keyof MainTabParamList> =
  BottomTabScreenProps<MainTabParamList, T>;
