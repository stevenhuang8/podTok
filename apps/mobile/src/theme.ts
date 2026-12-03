import { DarkTheme, type Theme } from '@react-navigation/native';

/**
 * Dark, high-contrast palette for use in a car: readable at a glance, no glare at night.
 * Text on `background`/`surface` meets WCAG AA; `accent` is for primary actions only.
 */
export const colors = {
  background: '#000000',
  surface: '#16181D',
  surfaceRaised: '#22252C',
  border: '#3A3F49',
  text: '#FFFFFF',
  textMuted: '#B4BAC5',
  accent: '#FFB020',
  onAccent: '#000000',
  danger: '#FF6B6B',
} as const;

export const spacing = { xs: 4, sm: 8, md: 16, lg: 24, xl: 32 } as const;

export const type = {
  title: { fontSize: 32, fontWeight: '700' as const, color: colors.text },
  heading: { fontSize: 22, fontWeight: '600' as const, color: colors.text },
  body: { fontSize: 18, color: colors.text },
  caption: { fontSize: 15, color: colors.textMuted },
};

/** Minimum touch target. Apple asks for 44 pt; we go larger for use while seated in a car. */
export const MIN_TOUCH = 56;

export const navigationTheme: Theme = {
  ...DarkTheme,
  colors: {
    ...DarkTheme.colors,
    primary: colors.accent,
    background: colors.background,
    card: colors.surface,
    text: colors.text,
    border: colors.border,
    notification: colors.accent,
  },
};
