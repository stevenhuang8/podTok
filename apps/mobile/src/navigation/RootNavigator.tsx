import { createBottomTabNavigator } from '@react-navigation/bottom-tabs';
import { createNativeStackNavigator } from '@react-navigation/native-stack';
import React from 'react';
import { ActivityIndicator, StyleSheet, View } from 'react-native';

import { useAuth } from '../auth/AuthContext';
import { PlayerProvider } from '../player/PlayerContext';
import { SignInScreen } from '../screens/auth/SignInScreen';
import { SignUpScreen } from '../screens/auth/SignUpScreen';
import {
  FeedScreen,
  LibraryScreen,
  SettingsScreen,
} from '../screens/main/MainScreens';
import {
  FamilyModeScreen,
  OPMLImportScreen,
  TopicSelectionScreen,
} from '../screens/onboarding/OnboardingScreens';
import { colors } from '../theme';
import type {
  AuthStackParamList,
  MainTabParamList,
  OnboardingStackParamList,
} from './types';

const AuthStack = createNativeStackNavigator<AuthStackParamList>();
const OnboardingStack = createNativeStackNavigator<OnboardingStackParamList>();
const Tabs = createBottomTabNavigator<MainTabParamList>();

const stackOptions = {
  headerShown: false,
  contentStyle: { backgroundColor: colors.background },
};

function AuthNavigator() {
  return (
    <AuthStack.Navigator screenOptions={stackOptions}>
      <AuthStack.Screen name="SignIn" component={SignInScreen} />
      <AuthStack.Screen name="SignUp" component={SignUpScreen} />
    </AuthStack.Navigator>
  );
}

function OnboardingNavigator() {
  return (
    <OnboardingStack.Navigator screenOptions={stackOptions}>
      <OnboardingStack.Screen
        name="TopicSelection"
        component={TopicSelectionScreen}
      />
      <OnboardingStack.Screen name="OPMLImport" component={OPMLImportScreen} />
      <OnboardingStack.Screen name="FamilyMode" component={FamilyModeScreen} />
    </OnboardingStack.Navigator>
  );
}

function MainNavigator({ userId }: { userId: string }) {
  return (
    <PlayerProvider userId={userId}>
      <MainTabs />
    </PlayerProvider>
  );
}

function MainTabs() {
  return (
    <Tabs.Navigator
      screenOptions={{
        headerShown: false,
        tabBarActiveTintColor: colors.accent,
        tabBarInactiveTintColor: colors.textMuted,
        tabBarStyle: {
          backgroundColor: colors.surface,
          borderTopColor: colors.border,
        },
        tabBarLabelStyle: { fontSize: 14, fontWeight: '600' },
        tabBarIconStyle: { display: 'none' }, // labels only until there are icons
      }}
    >
      <Tabs.Screen
        name="Feed"
        component={FeedScreen}
        options={{ title: 'Now playing' }}
      />
      <Tabs.Screen name="Library" component={LibraryScreen} />
      <Tabs.Screen name="Settings" component={SettingsScreen} />
    </Tabs.Navigator>
  );
}

/** Signed out → auth; signed in but not onboarded → onboarding; otherwise the app. */
export function RootNavigator() {
  const { state } = useAuth();
  if (state.status === 'loading') {
    return (
      <View style={styles.loading} testID="loading">
        <ActivityIndicator color={colors.accent} size="large" />
      </View>
    );
  }
  if (state.status === 'signedOut') {
    return <AuthNavigator />;
  }
  if (!state.user.onboarding_completed) {
    return <OnboardingNavigator />;
  }
  return <MainNavigator userId={state.user.id} />;
}

const styles = StyleSheet.create({
  loading: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.background,
  },
});
