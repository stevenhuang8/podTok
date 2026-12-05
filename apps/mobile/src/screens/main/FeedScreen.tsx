import React from 'react';
import {
  ActivityIndicator,
  Image,
  Pressable,
  StyleSheet,
  Text,
  View,
} from 'react-native';

import { Body, Button, ErrorText, Screen, Title } from '../../components/ui';
import { usePlayer, usePlayerState } from '../../player/PlayerContext';
import { colors, MIN_TOUCH, spacing, type } from '../../theme';

export function formatTime(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

const PHASE_LABEL = {
  intro: 'Intro',
  replay: 'About this clip',
  segment: null,
  episode: 'Full episode',
} as const;

/** The drive player: one big play/pause, skip and back, and the feedback buttons. */
export function FeedScreen() {
  const player = usePlayer();
  const state = usePlayerState();

  if (state.status === 'idle' || state.status === 'error') {
    return (
      <Screen>
        <Title>Ready when you are</Title>
        <Body muted>
          Short clips from podcasts, picked for you. Each one starts with a
          quick spoken intro.
        </Body>
        {state.error ? <ErrorText>{state.error}</ErrorText> : null}
        <Button
          testID="start-drive"
          label="Start drive"
          onPress={() => player.startDrive()}
        />
      </Screen>
    );
  }

  if (state.status === 'starting') {
    return (
      <Screen>
        <View style={styles.center} testID="player-loading">
          <ActivityIndicator color={colors.accent} size="large" />
          <Body muted>Finding something good…</Body>
        </View>
      </Screen>
    );
  }

  const endDrive = (
    <Button
      testID="end-drive"
      variant="ghost"
      label="End drive"
      onPress={() => player.endDrive()}
    />
  );

  const { current, episode, phase, library } = state;
  if (
    state.status === 'out_of_segments' ||
    !(current || (library && episode))
  ) {
    return (
      <Screen>
        <Title>That's everything for now</Title>
        <Body muted>New clips are added all the time. Check back soon.</Body>
        {state.canKeepGoing ? (
          <Button
            testID="keep-going"
            label="Keep going with that episode"
            onPress={() => player.keepGoing()}
          />
        ) : null}
        {endDrive}
      </Screen>
    );
  }

  const label = library
    ? 'From your library'
    : phase
    ? PHASE_LABEL[phase]
    : null;
  const artwork = episode?.artwork_url ?? current?.artwork_url ?? null;
  const showName = current?.show_name ?? episode?.show_title ?? '';
  const title = episode?.title ?? current?.title ?? showName;
  const fraction =
    state.durationMs > 0 ? Math.min(1, state.positionMs / state.durationMs) : 0;
  const playing = state.status === 'playing';

  return (
    <Screen scroll>
      <View style={styles.nowPlaying}>
        {artwork ? (
          <Image
            source={{ uri: artwork }}
            style={styles.artwork}
            accessibilityIgnoresInvertColors
          />
        ) : (
          <View style={[styles.artwork, styles.artworkBlank]} />
        )}
        <View style={styles.titles}>
          {label ? (
            <Text style={styles.phase} testID="phase">
              {label}
            </Text>
          ) : null}
          <Text style={type.heading} numberOfLines={3} testID="segment-title">
            {title}
          </Text>
          <Text style={type.caption} testID="show-name">
            {showName}
          </Text>
        </View>
      </View>

      <View
        style={styles.track}
        accessibilityRole="progressbar"
        accessibilityValue={{
          min: 0,
          max: 100,
          now: Math.round(fraction * 100),
        }}
      >
        <View style={[styles.fill, { width: `${fraction * 100}%` }]} />
      </View>
      <View style={styles.times}>
        <Text style={type.caption}>{formatTime(state.positionMs)}</Text>
        <Text style={type.caption}>{formatTime(state.durationMs)}</Text>
      </View>

      <View style={styles.transport}>
        <RoundButton
          testID="back"
          label="Back 15 seconds"
          glyph="⟲"
          onPress={() => player.back()}
        />
        <RoundButton
          testID="play-pause"
          label={playing ? 'Pause' : 'Play'}
          glyph={playing ? '❚❚' : '▶'}
          big
          onPress={() => player.togglePlay()}
        />
        <RoundButton
          testID="skip"
          label={library ? 'Stop the episode' : 'Skip'}
          glyph="⏭"
          onPress={() => player.skip()}
        />
      </View>

      {state.notice ? (
        <Text
          style={styles.notice}
          accessibilityLiveRegion="polite"
          testID="notice"
        >
          {state.notice}
        </Text>
      ) : null}

      {state.canKeepGoing ? (
        <Button
          testID="keep-going"
          label="Keep going — play the full episode"
          onPress={() => player.keepGoing()}
        />
      ) : null}

      {library ? (
        <Button
          testID="leave-episode"
          variant="secondary"
          label={state.sessionId ? 'Back to the drive' : 'Stop'}
          onPress={() => player.skip()}
        />
      ) : (
        <View style={styles.grid}>
          <Chip
            testID="not-for-me"
            label="Not for me"
            onPress={() => player.notForMe()}
          />
          <Chip
            testID="more-like-this"
            label="More like this"
            onPress={() => player.moreLikeThis()}
          />
          <Chip
            testID="save"
            label={state.saved ? 'Saved ✓' : 'Save'}
            disabled={state.saved}
            onPress={() => player.save()}
          />
          <Chip
            testID="what-is-this"
            label="What is this?"
            onPress={() => player.whatIsThis()}
          />
        </View>
      )}
      {state.sessionId ? endDrive : null}
    </Screen>
  );
}

function RoundButton({
  label,
  glyph,
  onPress,
  big = false,
  testID,
}: {
  label: string;
  glyph: string;
  onPress: () => void;
  big?: boolean;
  testID: string;
}) {
  return (
    <Pressable
      testID={testID}
      accessibilityRole="button"
      accessibilityLabel={label}
      onPress={onPress}
      style={({ pressed }) => [
        styles.round,
        big && styles.roundBig,
        pressed && styles.pressed,
      ]}
    >
      <Text style={[styles.glyph, big && styles.glyphBig]}>{glyph}</Text>
    </Pressable>
  );
}

function Chip({
  label,
  onPress,
  disabled = false,
  testID,
}: {
  label: string;
  onPress: () => void;
  disabled?: boolean;
  testID: string;
}) {
  return (
    <Pressable
      testID={testID}
      accessibilityRole="button"
      accessibilityLabel={label}
      accessibilityState={{ disabled }}
      disabled={disabled}
      onPress={onPress}
      style={({ pressed }) => [
        styles.chip,
        pressed && styles.pressed,
        disabled && styles.disabled,
      ]}
    >
      <Text style={styles.chipText}>{label}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  center: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    gap: spacing.md,
  },
  nowPlaying: { flexDirection: 'row', gap: spacing.md, alignItems: 'center' },
  artwork: { width: 112, height: 112, borderRadius: 12 },
  artworkBlank: { backgroundColor: colors.surfaceRaised },
  titles: { flex: 1, gap: spacing.xs },
  phase: { color: colors.accent, fontSize: 15, fontWeight: '700' },
  track: {
    height: 8,
    borderRadius: 4,
    backgroundColor: colors.surfaceRaised,
    overflow: 'hidden',
  },
  fill: { height: 8, backgroundColor: colors.accent },
  times: { flexDirection: 'row', justifyContent: 'space-between' },
  transport: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-evenly',
    marginVertical: spacing.md,
  },
  round: {
    width: 80,
    height: 80,
    borderRadius: 40,
    backgroundColor: colors.surfaceRaised,
    alignItems: 'center',
    justifyContent: 'center',
  },
  roundBig: {
    width: 112,
    height: 112,
    borderRadius: 56,
    backgroundColor: colors.accent,
  },
  glyph: { color: colors.text, fontSize: 30 },
  glyphBig: { color: colors.onAccent, fontSize: 40 },
  pressed: { opacity: 0.7 },
  disabled: { opacity: 0.5 },
  notice: { ...type.body, color: colors.accent, textAlign: 'center' },
  grid: { flexDirection: 'row', flexWrap: 'wrap', gap: spacing.sm },
  chip: {
    flexGrow: 1,
    flexBasis: '45%',
    minHeight: MIN_TOUCH,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.border,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: spacing.sm,
  },
  chipText: { ...type.body, fontWeight: '600' },
});
