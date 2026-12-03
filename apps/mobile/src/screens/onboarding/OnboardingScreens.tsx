import {
  errorCodes,
  isErrorWithCode,
  pick,
  types,
} from '@react-native-documents/picker';
import React, { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  Switch,
  Text,
  View,
} from 'react-native';

import { errorMessage } from '../../api/client';
import { fetchTopics } from '../../api/onboarding';
import type { Topic } from '../../api/types';
import { Body, Button, ErrorText, Screen, Title } from '../../components/ui';
import type { OnboardingScreenProps, OpmlFile } from '../../navigation/types';
import { colors, MIN_TOUCH, spacing, type } from '../../theme';
import { topicEmoji } from './topicEmoji';
import { useFinishOnboarding } from './useFinishOnboarding';

export const MIN_TOPICS = 3;
const STEPS = 3;

function BackButton({ onPress }: { onPress: () => void }) {
  return (
    <Button testID="back" variant="ghost" label="Back" onPress={onPress} />
  );
}

function Progress({ step }: { step: number }) {
  return (
    <View
      style={styles.progress}
      accessibilityRole="progressbar"
      accessibilityLabel={`Step ${step} of ${STEPS}`}
      accessibilityValue={{ min: 1, max: STEPS, now: step }}
    >
      <View style={styles.progressBars}>
        {Array.from({ length: STEPS }, (_, i) => (
          <View
            key={i}
            style={[styles.progressBar, i < step && styles.progressBarDone]}
          />
        ))}
      </View>
      <Text style={type.caption}>
        {step}/{STEPS}
      </Text>
    </View>
  );
}

// --- 1. Topics ------------------------------------------------------------------------

function TopicCard({
  topic,
  selected,
  onToggle,
}: {
  topic: Topic;
  selected: boolean;
  onToggle: () => void;
}) {
  return (
    <Pressable
      testID={`topic-${topic.slug}`}
      accessibilityRole="checkbox"
      accessibilityLabel={topic.name}
      accessibilityState={{ checked: selected }}
      onPress={onToggle}
      style={({ pressed }) => [
        styles.card,
        selected && styles.cardSelected,
        pressed && styles.pressed,
      ]}
    >
      <Text style={styles.cardIcon} importantForAccessibility="no">
        {topicEmoji(topic.slug)}
      </Text>
      <Text
        style={[styles.cardLabel, selected && styles.cardLabelSelected]}
        numberOfLines={2}
      >
        {topic.name}
      </Text>
    </Pressable>
  );
}

export function TopicSelectionScreen({
  navigation,
}: OnboardingScreenProps<'TopicSelection'>) {
  const [topics, setTopics] = useState<Topic[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const skip = useFinishOnboarding();

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      setTopics(await fetchTopics());
    } catch (e) {
      setLoadError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const toggle = (id: number) =>
    setSelected(prev => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });

  const remaining = MIN_TOPICS - selected.size;

  return (
    <Screen scroll>
      <Progress step={1} />
      <Title>What do you like to hear about?</Title>
      <Body muted>Pick at least {MIN_TOPICS}. You can change these later.</Body>

      {loadError ? (
        <>
          <ErrorText>{loadError}</ErrorText>
          <Button variant="secondary" label="Try again" onPress={load} />
        </>
      ) : topics === null ? (
        <ActivityIndicator
          testID="topics-loading"
          color={colors.accent}
          size="large"
        />
      ) : (
        <View style={styles.grid}>
          {topics
            .filter(t => t.parent_id === null)
            .map(t => (
              <TopicCard
                key={t.id}
                topic={t}
                selected={selected.has(t.id)}
                onToggle={() => toggle(t.id)}
              />
            ))}
        </View>
      )}

      <Button
        testID="topics-next"
        label={remaining > 0 ? `Pick ${remaining} more` : 'Next'}
        disabled={remaining > 0}
        onPress={() =>
          navigation.navigate('OPMLImport', { topicIds: [...selected] })
        }
      />
      {skip.error ? <ErrorText>{skip.error}</ErrorText> : null}
      <Button
        testID="skip-onboarding"
        variant="ghost"
        label="Skip setup, start listening"
        loading={skip.busy}
        onPress={() => skip.finish({ topicIds: [], familyMode: false })}
      />
    </Screen>
  );
}

// --- 2. OPML import -------------------------------------------------------------------

const OPML_EXTENSIONS = ['.opml', '.xml'];

export function OPMLImportScreen({
  navigation,
  route,
}: OnboardingScreenProps<'OPMLImport'>) {
  const [file, setFile] = useState<OpmlFile | null>(null);
  const [error, setError] = useState<string | null>(null);

  const choose = async () => {
    setError(null);
    try {
      // OPML has no registered MIME/UTType on most devices, so allow any file and check
      // the extension; the server validates the content.
      const [picked] = await pick({ type: [types.allFiles] });
      const name = picked.name ?? 'subscriptions.opml';
      if (!OPML_EXTENSIONS.some(ext => name.toLowerCase().endsWith(ext))) {
        setError(
          'That doesn’t look like an OPML file. Export one from your podcast app.',
        );
        return;
      }
      setFile({ uri: picked.uri, name, type: picked.type ?? 'text/x-opml' });
    } catch (e) {
      if (isErrorWithCode(e) && e.code === errorCodes.OPERATION_CANCELED) {
        return;
      }
      setError('Couldn’t open that file.');
    }
  };

  const next = (opml: OpmlFile | null) =>
    navigation.navigate('FamilyMode', {
      topicIds: route.params.topicIds,
      opml,
    });

  return (
    <Screen scroll>
      <Progress step={2} />
      <Title>Import your podcasts</Title>
      <Body muted>
        Optional. Export an OPML file from your podcast app (usually under
        Settings → Export) and we’ll include shows you already follow.
      </Body>
      {file ? (
        <View style={styles.fileRow} testID="opml-selected">
          <Body>📄 {file.name}</Body>
          <Button
            variant="ghost"
            label="Remove"
            onPress={() => setFile(null)}
          />
        </View>
      ) : (
        <Button
          testID="choose-opml"
          variant="secondary"
          label="Choose OPML file"
          onPress={choose}
        />
      )}
      {error ? <ErrorText>{error}</ErrorText> : null}
      <Button
        testID="opml-next"
        label={file ? 'Next' : 'Skip'}
        onPress={() => next(file)}
      />
      <BackButton onPress={navigation.goBack} />
    </Screen>
  );
}

// --- 3. Family mode -------------------------------------------------------------------

export function FamilyModeScreen({
  navigation,
  route,
}: OnboardingScreenProps<'FamilyMode'>) {
  const [familyMode, setFamilyMode] = useState(false);
  const { finish, busy, error } = useFinishOnboarding();

  return (
    <Screen scroll>
      <Progress step={3} />
      <Title>Family mode</Title>
      {/* The whole row toggles (big target); the Switch is the accessible control. */}
      <Pressable
        style={styles.switchRow}
        onPress={() => setFamilyMode(v => !v)}
        accessible={false}
        testID="family-mode-row"
      >
        <View style={styles.switchText}>
          <Body>Filter explicit content</Body>
          <Body muted>Good when kids are in the car. Change it any time.</Body>
        </View>
        <Switch
          testID="family-mode"
          accessibilityLabel="Filter explicit content"
          value={familyMode}
          onValueChange={setFamilyMode}
          trackColor={{ true: colors.accent, false: colors.border }}
        />
      </Pressable>
      {error ? <ErrorText>{error}</ErrorText> : null}
      <Button
        testID="finish"
        label="Finish"
        loading={busy}
        onPress={() =>
          finish({
            topicIds: route.params.topicIds,
            familyMode,
            opml: route.params.opml,
          })
        }
      />
      <BackButton onPress={navigation.goBack} />
    </Screen>
  );
}

const styles = StyleSheet.create({
  progress: { flexDirection: 'row', alignItems: 'center', gap: spacing.md },
  progressBars: { flex: 1, flexDirection: 'row', gap: spacing.xs },
  progressBar: {
    flex: 1,
    height: 6,
    borderRadius: 3,
    backgroundColor: colors.surfaceRaised,
  },
  progressBarDone: { backgroundColor: colors.accent },
  grid: { flexDirection: 'row', flexWrap: 'wrap', gap: spacing.sm },
  card: {
    width: '48%',
    minHeight: MIN_TOUCH * 1.6,
    borderRadius: 14,
    borderWidth: 2,
    borderColor: colors.border,
    backgroundColor: colors.surface,
    padding: spacing.md,
    justifyContent: 'center',
    gap: spacing.xs,
  },
  cardSelected: {
    borderColor: colors.accent,
    backgroundColor: colors.surfaceRaised,
  },
  pressed: { opacity: 0.75 },
  cardIcon: { fontSize: 26 },
  cardLabel: { fontSize: 17, fontWeight: '600', color: colors.textMuted },
  cardLabelSelected: { color: colors.text },
  fileRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    minHeight: MIN_TOUCH,
    borderRadius: 12,
    backgroundColor: colors.surface,
    paddingLeft: spacing.md,
  },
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
});
