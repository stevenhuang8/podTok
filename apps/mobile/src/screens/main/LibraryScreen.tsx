import { useFocusEffect } from '@react-navigation/native';
import React, { useCallback, useState } from 'react';
import {
  ActivityIndicator,
  FlatList,
  Image,
  Pressable,
  RefreshControl,
  StyleSheet,
  Text,
  View,
} from 'react-native';

import { errorMessage } from '../../api/client';
import { fetchLibrary, removeFromLibrary } from '../../api/library';
import type { LibraryItem } from '../../api/types';
import { SwipeToDelete } from '../../components/SwipeToDelete';
import { Body, Button, ErrorText, Screen, Title } from '../../components/ui';
import type { MainTabProps } from '../../navigation/types';
import { usePlayer } from '../../player/PlayerContext';
import { colors, MIN_TOUCH, spacing, type } from '../../theme';
import { formatTime } from './FeedScreen';

/** Saved episodes: tap to resume, swipe left to remove, pull to refresh. */
export function LibraryScreen({ navigation }: MainTabProps<'Library'>) {
  const player = usePlayer();
  const [items, setItems] = useState<LibraryItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async () => {
    setError(null);
    try {
      setItems(await fetchLibrary());
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);

  // Positions change while listening and saves happen in the player: reload on focus.
  useFocusEffect(
    useCallback(() => {
      load();
    }, [load]),
  );

  const refresh = async () => {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  };

  const remove = async (item: LibraryItem) => {
    const index = items?.findIndex(i => i.episode_id === item.episode_id) ?? -1;
    setItems(
      list => list?.filter(i => i.episode_id !== item.episode_id) ?? null,
    );
    try {
      await removeFromLibrary(item.episode_id);
    } catch (e) {
      // Put just this one back where it was (other removals may have happened since).
      setItems(list => {
        if (!list || list.some(i => i.episode_id === item.episode_id)) {
          return list;
        }
        const next = [...list];
        next.splice(Math.max(0, Math.min(index, next.length)), 0, item);
        return next;
      });
      setError(errorMessage(e));
    }
  };

  const play = (item: LibraryItem) => {
    player.playFromLibrary(item);
    navigation.navigate('Feed');
  };

  if (items === null) {
    return (
      <Screen>
        <Title>Library</Title>
        {error ? (
          <>
            <ErrorText>{error}</ErrorText>
            <Button variant="secondary" label="Try again" onPress={load} />
          </>
        ) : (
          <ActivityIndicator
            testID="library-loading"
            color={colors.accent}
            size="large"
          />
        )}
      </Screen>
    );
  }

  return (
    <Screen>
      <Title>Library</Title>
      {error ? <ErrorText>{error}</ErrorText> : null}
      <FlatList
        testID="library-list"
        data={items}
        keyExtractor={i => i.episode_id}
        contentContainerStyle={styles.list}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={refresh}
            tintColor={colors.accent}
          />
        }
        ListEmptyComponent={
          <View testID="library-empty" style={styles.empty}>
            <Body>Nothing saved yet.</Body>
            <Body muted>
              Tap Save while a clip plays and its episode lands here, ready to
              finish later.
            </Body>
          </View>
        }
        renderItem={({ item }) => (
          <SwipeToDelete
            testID={`library-${item.episode_id}`}
            label={item.title}
            onDelete={() => remove(item)}
          >
            <LibraryRow item={item} onPress={() => play(item)} />
          </SwipeToDelete>
        )}
      />
    </Screen>
  );
}

function LibraryRow({
  item,
  onPress,
}: {
  item: LibraryItem;
  onPress: () => void;
}) {
  const fraction =
    item.duration_ms && item.position_ms > 0
      ? Math.min(1, item.position_ms / item.duration_ms)
      : 0;
  const left =
    item.duration_ms && item.position_ms > 0
      ? `${formatTime(item.duration_ms - item.position_ms)} left`
      : item.duration_ms
      ? formatTime(item.duration_ms)
      : null;
  return (
    <Pressable
      testID={`play-${item.episode_id}`}
      accessibilityRole="button"
      accessibilityLabel={`Play ${item.title}, ${item.show_title}`}
      accessibilityHint={left ?? undefined}
      onPress={onPress}
      style={({ pressed }) => [styles.row, pressed && styles.pressed]}
    >
      {item.artwork_url ? (
        <Image
          source={{ uri: item.artwork_url }}
          style={styles.thumb}
          accessibilityIgnoresInvertColors
        />
      ) : (
        <View style={[styles.thumb, styles.thumbBlank]} />
      )}
      <View style={styles.text}>
        <Text style={styles.title} numberOfLines={2}>
          {item.title}
        </Text>
        <Text style={type.caption} numberOfLines={1}>
          {item.show_title}
          {left ? ` · ${left}` : ''}
        </Text>
        {fraction > 0 ? (
          <View style={styles.track} testID={`progress-${item.episode_id}`}>
            <View style={[styles.fill, { width: `${fraction * 100}%` }]} />
          </View>
        ) : null}
      </View>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  list: { gap: spacing.sm, paddingBottom: spacing.xl, flexGrow: 1 },
  empty: { gap: spacing.sm, paddingTop: spacing.lg },
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    minHeight: MIN_TOUCH + spacing.lg,
    paddingVertical: spacing.sm,
    paddingHorizontal: spacing.sm,
  },
  pressed: { opacity: 0.7 },
  thumb: { width: 64, height: 64, borderRadius: 8 },
  thumbBlank: { backgroundColor: colors.surfaceRaised },
  text: { flex: 1, gap: spacing.xs },
  title: { ...type.body, fontWeight: '600' },
  track: {
    height: 4,
    borderRadius: 2,
    backgroundColor: colors.surfaceRaised,
    overflow: 'hidden',
  },
  fill: { height: 4, backgroundColor: colors.accent },
});
