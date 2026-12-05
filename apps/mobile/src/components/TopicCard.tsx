import React from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import type { Topic } from '../api/types';
import { topicEmoji } from '../screens/onboarding/topicEmoji';
import { colors, MIN_TOUCH, spacing } from '../theme';

/** A big checkable topic tile (onboarding and Settings). */
export function TopicCard({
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

/** Top-level topics as a two-column grid of TopicCards. */
export function TopicGrid({
  topics,
  selected,
  onToggle,
}: {
  topics: Topic[];
  selected: ReadonlySet<number>;
  onToggle: (id: number) => void;
}) {
  return (
    <View style={styles.grid}>
      {topics
        .filter(t => t.parent_id === null)
        .map(t => (
          <TopicCard
            key={t.id}
            topic={t}
            selected={selected.has(t.id)}
            onToggle={() => onToggle(t.id)}
          />
        ))}
    </View>
  );
}

/** Add `id` to the set if missing, remove it if present (returns a new set). */
export function toggled(set: ReadonlySet<number>, id: number): Set<number> {
  const next = new Set(set);
  if (next.has(id)) {
    next.delete(id);
  } else {
    next.add(id);
  }
  return next;
}

const styles = StyleSheet.create({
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
});
