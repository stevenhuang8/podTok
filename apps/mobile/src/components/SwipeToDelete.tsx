import React, { useMemo, useRef } from 'react';
import {
  Animated,
  PanResponder,
  Pressable,
  StyleSheet,
  Text,
  View,
} from 'react-native';

import { colors, spacing, type } from '../theme';

const REVEAL = 112; // width of the Remove button behind the row

/**
 * A row that slides left to reveal a Remove button (core RN gestures, no extra native
 * module). Screen readers get the same thing as a "Remove" accessibility action.
 */
export function SwipeToDelete({
  children,
  onDelete,
  label,
  testID,
}: {
  children: React.ReactNode;
  onDelete: () => void;
  /** What the row is, for the accessibility action's announcement. */
  label: string;
  testID?: string;
}) {
  const x = useRef(new Animated.Value(0)).current;
  const open = useRef(false);

  const settle = (toOpen: boolean) => {
    open.current = toOpen;
    Animated.spring(x, {
      toValue: toOpen ? -REVEAL : 0,
      useNativeDriver: true,
      bounciness: 0,
    }).start();
  };

  const responder = useMemo(
    () =>
      PanResponder.create({
        // Only clearly horizontal drags: vertical ones scroll the list.
        onMoveShouldSetPanResponder: (_, g) =>
          Math.abs(g.dx) > 12 && Math.abs(g.dx) > Math.abs(g.dy) * 1.5,
        onPanResponderMove: (_, g) => {
          const base = open.current ? -REVEAL : 0;
          x.setValue(Math.min(0, Math.max(-REVEAL * 1.5, base + g.dx)));
        },
        onPanResponderRelease: (_, g) => {
          const base = open.current ? -REVEAL : 0;
          settle(base + g.dx < -REVEAL / 2);
        },
        onPanResponderTerminate: () => settle(open.current),
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [x],
  );

  return (
    <View style={styles.container}>
      <Pressable
        testID={testID ? `${testID}-remove` : undefined}
        accessibilityRole="button"
        accessibilityLabel={`Remove ${label}`}
        onPress={onDelete}
        style={styles.remove}
      >
        <Text style={styles.removeText}>Remove</Text>
      </Pressable>
      <Animated.View
        testID={testID}
        style={[styles.row, { transform: [{ translateX: x }] }]}
        accessibilityActions={[{ name: 'delete', label: 'Remove' }]}
        onAccessibilityAction={e => {
          if (e.nativeEvent.actionName === 'delete') {
            onDelete();
          }
        }}
        {...responder.panHandlers}
      >
        {children}
      </Animated.View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { borderRadius: 14, overflow: 'hidden' },
  remove: {
    position: 'absolute',
    top: 0,
    bottom: 0,
    right: 0,
    width: REVEAL,
    backgroundColor: colors.danger,
    alignItems: 'center',
    justifyContent: 'center',
  },
  removeText: { ...type.body, fontWeight: '700', color: colors.onAccent },
  row: { backgroundColor: colors.surface, paddingHorizontal: spacing.xs },
});
