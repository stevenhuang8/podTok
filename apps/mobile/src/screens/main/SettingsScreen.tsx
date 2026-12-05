import React, { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Linking,
  Pressable,
  StyleSheet,
  Switch,
  Text,
  View,
} from 'react-native';

import { updateMe } from '../../api/account';
import { errorMessage } from '../../api/client';
import {
  fetchOnboarding,
  fetchTopics,
  submitOnboarding,
} from '../../api/onboarding';
import type { PlaybackEvent, Topic } from '../../api/types';
import { useAuth, useUser } from '../../auth/AuthContext';
import { TopicGrid, toggled } from '../../components/TopicCard';
import { Body, Button, ErrorText, Screen, Title } from '../../components/ui';
import { PRIVACY_POLICY_URL, TERMS_URL } from '../../config';
import { EventQueue } from '../../player/eventQueue';
import { usePlayer } from '../../player/PlayerContext';
import { colors, MIN_TOUCH, spacing, type } from '../../theme';
import { version as APP_VERSION } from '../../../package.json';

const sameSet = (a: ReadonlySet<number>, b: ReadonlySet<number>) =>
  a.size === b.size && [...a].every(x => b.has(x));

export function SettingsScreen() {
  return (
    <Screen scroll>
      <Title>Settings</Title>
      <FamilyModeSetting />
      <InterestsSetting />
      <AccountSetting />
      <AboutSetting />
      {__DEV__ ? <DebugSetting /> : null}
    </Screen>
  );
}

function Section({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <View style={styles.section}>
      <Text style={type.heading} accessibilityRole="header">
        {title}
      </Text>
      {children}
    </View>
  );
}

// --- Family mode ------------------------------------------------------------------------

function FamilyModeSetting() {
  const user = useUser();
  const { updateUser } = useAuth();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const change = async (on: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await updateUser(await updateMe({ family_mode: on }));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section title="Family mode">
      {/* The whole row toggles (big target); the Switch is the accessible control. */}
      <Pressable
        style={styles.switchRow}
        onPress={() => !busy && change(!user.family_mode)}
        accessible={false}
        testID="family-mode-row"
      >
        <View style={styles.switchText}>
          <Body>Filter explicit content</Body>
          <Body muted>Applies from the next clip.</Body>
        </View>
        <Switch
          testID="family-mode"
          accessibilityLabel="Filter explicit content"
          value={user.family_mode}
          disabled={busy}
          onValueChange={change}
          trackColor={{ true: colors.accent, false: colors.border }}
        />
      </Pressable>
      {error ? <ErrorText>{error}</ErrorText> : null}
    </Section>
  );
}

// --- Interests --------------------------------------------------------------------------

function InterestsSetting() {
  const user = useUser();
  const { updateUser } = useAuth();
  const [topics, setTopics] = useState<Topic[] | null>(null);
  const [saved, setSaved] = useState<Set<number>>(new Set());
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [all, state] = await Promise.all([
        fetchTopics(),
        fetchOnboarding(),
      ]);
      setTopics(all);
      setSaved(new Set(state.topic_ids));
      setSelected(new Set(state.topic_ids));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const save = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      // Re-posting onboarding replaces the chosen topics; interests from imported
      // subscriptions are kept by the server. Family mode is sent unchanged.
      const state = await submitOnboarding({
        topicIds: [...selected],
        familyMode: user.family_mode,
      });
      setSaved(new Set(state.topic_ids));
      setSelected(new Set(state.topic_ids));
      await updateUser({
        ...user,
        family_mode: state.family_mode,
        onboarding_completed: state.onboarding_completed,
      });
      setNotice('Saved. Your next clips will follow these.');
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const changed = !sameSet(saved, selected);

  return (
    <Section title="Interests">
      {topics === null && !error ? (
        <ActivityIndicator
          testID="interests-loading"
          color={colors.accent}
          size="large"
        />
      ) : null}
      {topics ? (
        <>
          <Body muted>
            {selected.size === 0
              ? 'No topics picked: you get a mix of everything.'
              : `${selected.size} picked.`}
          </Body>
          <TopicGrid
            topics={topics}
            selected={selected}
            onToggle={id => {
              setNotice(null);
              setSelected(prev => toggled(prev, id));
            }}
          />
          <Button
            testID="save-interests"
            label={changed ? 'Save interests' : 'Interests saved'}
            disabled={!changed}
            loading={busy}
            onPress={save}
          />
        </>
      ) : null}
      {notice ? <Body muted>{notice}</Body> : null}
      {error ? (
        <>
          <ErrorText>{error}</ErrorText>
          {topics === null ? (
            <Button variant="secondary" label="Try again" onPress={load} />
          ) : null}
        </>
      ) : null}
    </Section>
  );
}

// --- Account ----------------------------------------------------------------------------

function AccountSetting() {
  const user = useUser();
  const { signOut } = useAuth();
  const player = usePlayer();
  const [busy, setBusy] = useState(false);

  const doSignOut = async () => {
    setBusy(true);
    // End the drive and upload its events while the token is still valid.
    await player.endDrive();
    await player.events.flush().catch(() => undefined);
    await signOut();
  };

  return (
    <Section title="Account">
      <Body>{user.email ?? 'Signed in'}</Body>
      <Body muted>Signed in with {PROVIDER_NAMES[user.auth_provider]}</Body>
      <Button
        testID="sign-out"
        variant="secondary"
        label="Sign out"
        loading={busy}
        onPress={doSignOut}
      />
    </Section>
  );
}

const PROVIDER_NAMES: Record<string, string> = {
  email: 'email',
  apple: 'Apple',
  google: 'Google',
};

// --- About ------------------------------------------------------------------------------

function AboutSetting() {
  return (
    <Section title="About">
      <Body muted>pod_tok {APP_VERSION}</Body>
      <LinkRow label="Privacy policy" url={PRIVACY_POLICY_URL} />
      <LinkRow label="Terms of service" url={TERMS_URL} />
    </Section>
  );
}

function LinkRow({ label, url }: { label: string; url: string }) {
  return (
    <Pressable
      accessibilityRole="link"
      accessibilityLabel={label}
      onPress={() => Linking.openURL(url).catch(() => undefined)}
      style={({ pressed }) => [styles.link, pressed && styles.pressed]}
    >
      <Text style={styles.linkText}>{label}</Text>
    </Pressable>
  );
}

// --- Debug (development builds only) ----------------------------------------------------

function DebugSetting() {
  const user = useUser();
  const { updateUser } = useAuth();
  const player = usePlayer();
  const queue = player.events instanceof EventQueue ? player.events : null;
  const [pending, setPending] = useState(queue?.size ?? 0);
  const [recent, setRecent] = useState<PlaybackEvent[]>(queue?.recent ?? []);
  const [notice, setNotice] = useState<string | null>(null);

  const refresh = () => {
    setPending(queue?.size ?? 0);
    setRecent(queue?.recent ?? []);
  };

  return (
    <Section title="Debug">
      <Text style={type.caption} testID="pending-events">
        Events waiting to upload: {pending}
      </Text>
      <Button
        testID="upload-events"
        variant="secondary"
        label="Upload events now"
        onPress={async () => {
          await player.events.flush();
          refresh();
        }}
      />
      <Button
        testID="clear-cache"
        variant="secondary"
        label="Clear audio cache"
        onPress={async () => {
          await player.cache.clear();
          setNotice('Audio cache cleared');
        }}
      />
      <Button
        testID="reset-onboarding"
        variant="secondary"
        label="Show onboarding again"
        onPress={async () => {
          await player.endDrive();
          // Local only: finishing onboarding posts the choices again.
          await updateUser({ ...user, onboarding_completed: false });
        }}
      />
      {notice ? <Body muted>{notice}</Body> : null}
      <Button
        testID="show-log"
        variant="ghost"
        label="Refresh event log"
        onPress={refresh}
      />
      <View testID="event-log" style={styles.log}>
        {recent.length === 0 ? <Body muted>No events yet.</Body> : null}
        {recent.slice(0, 20).map(e => (
          <Text key={e.id} style={styles.logLine} numberOfLines={1}>
            {e.ts.slice(11, 19)} {e.type}
            {e.position_ms !== undefined ? ` @${e.position_ms}ms` : ''}
            {e.segment_id ? ` ${e.segment_id.slice(0, 8)}` : ''}
          </Text>
        ))}
      </View>
    </Section>
  );
}

const styles = StyleSheet.create({
  section: { gap: spacing.sm, marginTop: spacing.md },
  switchRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    minHeight: MIN_TOUCH,
    padding: spacing.md,
    borderRadius: 14,
    backgroundColor: colors.surface,
  },
  switchText: { flex: 1, gap: spacing.xs },
  link: { minHeight: MIN_TOUCH, justifyContent: 'center' },
  linkText: { ...type.body, color: colors.accent },
  pressed: { opacity: 0.7 },
  log: { gap: 2 },
  logLine: { fontSize: 13, color: colors.textMuted, fontFamily: 'Menlo' },
});
