/** Decorative icon per top-level topic slug (seeded by the API migration). */
const TOPIC_EMOJI: Record<string, string> = {
  business: '💼',
  technology: '💻',
  science: '🔬',
  history: '🏛️',
  news: '📰',
  politics: '🗳️',
  health: '🩺',
  sports: '🏅',
  arts: '🎨',
  comedy: '😂',
  'true-crime': '🔎',
  education: '🎓',
  'self-improvement': '🌱',
  parenting: '🧸',
  finance: '📈',
  environment: '🌍',
  philosophy: '🤔',
  psychology: '🧠',
  society: '🤝',
  culture: '🎭',
};

export function topicEmoji(slug: string): string {
  return TOPIC_EMOJI[slug] ?? '🎧';
}
